"""U-HUB-pull-overview person (timing, ADR-1191 V47, rule E-87): the reads of the Pull Requests page with a responsible
person and the database's maintenance of the stored responsible task (migration
`20261222190503_core_pull_responsible_task`), on the volume of `test_pull_overview_timing` with its backlog of 100,000
waiting read-log rows - 50 repositories with 1,000 pull requests each (900 open), 9,000 of them claimed by two persons'
tasks, the reader a person with 3,001 tasks and 4,000 open pull requests.

Before the stored task the person's count ran the rule of the responsible task over every open pull request of the
setting at each request, up to 154 ms per request on a work VM of 1 core beside that backlog. Now the job that stores
the figures of the page reads the stored task (`agent_hub.pulls.shown`), and the reads take the stored rows and figures
of the person in the workgroup (ADR-1516 section 13).

Measured, every single one through the hub app as a member's signed request on a real PostgreSQL: `CALLS` requests
each of `open-counts` (also with the age `24h`), `open-list` and `open-all` with the person, in a workgroup and over
every workgroup the reader reads, and `open-counts` with the bar of every person. Every request and every
statement the hub records under these routes (`agent_hub.http.timing`) stays below the maximum - no percentile, no
second round (ADR-1191 section 2). Then each kind of write that maintains the stored task, as single statements of the
hub's writer: a link, a changed title (also with the claim locks of `tasks.lock_claims`, the prefix's lock among them),
a new task (its audit lock and prefix lock; also one whose prefix a title names), a task with 4,500 links closed and
opened again, a repository of 1,000 pull requests no longer and again coordinated, and the sync's locks of all 50
repositories before it changes `coordinated` (all its statements together) - each below the maximum,
and the answer the same afterwards. The test prints the slowest, p99 and median, the figures of the hub call inventory.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every as every_open
from agent_hub.pulls import sync
from agent_hub.pulls import tasks as pull_tasks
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
    counted,
)
from tests.platform.hub.quiet import quiet

CALLS = 100
WRITES = 30
"""The writes of each kind of maintenance (a close and a reopen: `FLIPS` each)."""
FLIPS = 3
BOUND_MS = maximum.DEFAULT_MS
ROUTES = (
    "GET /v1/orgs/{org}/pulls/open-counts",
    "GET /v1/orgs/{org}/pulls/open-list",
    "GET /v1/orgs/{org}/pulls/open-all",
)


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
    """The slowest, p99 and median in ms."""
    ordered = sorted(took)
    p99 = ordered[max(len(ordered) * 99 // 100 - 1, 0)]
    return f"slowest {ordered[-1]:.1f} / p99 {p99:.1f} / median {statistics.median(took):.1f}"


def maintain(desk: Desk, tasks: dict[str, str]) -> dict[str, list[float]]:
    """Each kind of write that maintains the stored responsible task, one statement per transaction of the hub's writer,
    each statement's time in ms; the state afterwards is the state before (the task open again, the repository
    coordinated again, the links of the other person's pull requests)."""
    org, now = desk.scene.org, desk.hub.clock()
    took: dict[str, list[float]] = {}

    def timed(name: str, statement: str, params: dict[str, Any]) -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            connection.execute(statement, params)
            took.setdefault(name, []).append((time.perf_counter() - started) * 1000)

    with desk.hub.pool.connection() as connection:
        repos = {
            str(name): repo_id
            for repo_id, name in connection.execute(
                "SELECT id, full_name FROM hub.core_repo WHERE org_id = %s AND full_name = ANY(%s)",
                (org, ["example-org/repo-1", "example-org/repo-20"]),
            ).fetchall()
        }
    repo_1, repo_20 = repos["example-org/repo-1"], repos["example-org/repo-20"]
    for number in range(1, 2 * WRITES, 2):
        # a working link of the other person's task on one of its own pull requests (odd numbers): no answer changes
        timed(
            "link",
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%(id)s, %(org)s, %(repo)s, %(n)s, %(task)s, %(id)s, 'pushed', 'operation', %(now)s)",
            {"id": uuid7(), "org": org, "repo": repo_1, "n": number, "task": tasks["theirs"], "now": now},
        )
    for number in range(1, WRITES + 1):
        timed(
            "title",
            "UPDATE hub.core_pull SET title = 'Pull ' || number || ' again'"
            " WHERE repo_id = %(repo)s AND number = %(n)s",
            {"repo": repo_20, "n": number},
        )
    # a title that names the prefix of a task created after it, as the hub's writers write it: the claim locks with the
    # title (`tasks.lock_claims`: the prefix's lock shared, then the repository's), then the row
    for title in ("feedbe02 - named", "feedbe01 - named"):
        with desk.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            pull_tasks.lock_claims(connection, repo_20, org_id=UUID(org), title=title)
            took.setdefault("title's locks", []).append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            connection.execute(
                "UPDATE hub.core_pull SET title = %(t)s WHERE repo_id = %(repo)s AND number = 1",
                {"t": title, "repo": repo_20},
            )
            took.setdefault("title", []).append((time.perf_counter() - started) * 1000)
    # the sync's locks before it changes `coordinated` (`sync._lock_claims`): every repository of the organization,
    # in the order of their keys - all its statements together
    with desk.hub.pool.connection() as connection:
        pairs = {
            (alias, full_name): not coordinated
            for alias, full_name, coordinated in connection.execute(
                "SELECT alias, full_name, coordinated FROM hub.core_repo WHERE org_id = %s", (org,)
            ).fetchall()
        }
    for _ in range(FLIPS):
        with desk.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            sync._lock_claims(connection, org, pairs)
            took.setdefault("sync's locks of every repository", []).append((time.perf_counter() - started) * 1000)
    for index in range(WRITES):
        timed(
            "task",
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%(id)s, %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s)",
            {
                "id": "feedbe01-0000-7000-8000-000000000001" if index == 0 else uuid7(),
                "org": org,
                "wg": tasks["wg"],
                "owner": tasks["writer"],
                "now": now,
            },
        )
    for _ in range(FLIPS):
        # the reader's task of 4,500 `created` links closed and opened again
        timed(
            "task closed",
            "UPDATE hub.task SET state = 'closed', closed_at = %(now)s WHERE id = %(id)s",
            {"id": tasks["mine"], "now": now},
        )
        timed(
            "task opened again",
            "UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %(id)s",
            {"id": tasks["mine"]},
        )
        for coordinated in (False, True):
            timed(
                "repository coordinated",
                "UPDATE hub.core_repo SET coordinated = %(c)s WHERE id = %(repo)s",
                {"c": coordinated, "repo": repo_20},
            )
    return took


@pytest.mark.timing
def test_every_request_and_maintenance_of_the_person_read_stays_below_the_maximum(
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
    for statement in (SEED + CLAIMS).split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now, **tasks})
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    org, reader = desk.scene.org, desk.scene.reader.browser
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    counted(owner, migrated_db, org, now)
    counts, listed = f"/v1/orgs/{org}/pulls/open-counts", f"/v1/orgs/{org}/pulls/open-list"
    every = f"/v1/orgs/{org}/pulls/open-all"
    mine = {"wg": tasks["wg"], "person": tasks["reader"], "form": every_open.FORM}
    half = PULLS // 2 - PULLS // 10

    def answered() -> list[int | None]:
        answer = {row["repo"]: row["open"] for row in reader.get(counts, params=mine).json()["repos"]}
        return [answer[repo] for repo in SETTING]

    # the warm-up, not measured: the person's even numbers in the claimed repositories, none elsewhere
    assert answered() == [half] * CLAIMED + [0] * (REPOS - CLAIMED)
    assert reader.get(listed, params={"repo": "example-org/repo-1", **mine}).json()["open"] == half
    assert reader.get(every, params=mine).json()["total"] == half * CLAIMED
    # the same person over every workgroup the caller reads, one bar of the page, and all the bars (ADR-1516 section 16)
    whole = {"person": tasks["reader"], "form": every_open.FORM}
    bars = reader.get(counts).json()
    assert {bar["person"]: bar["open"] for bar in bars["people"]} == {
        tasks["reader"]: half * CLAIMED,
        tasks["writer"]: half * CLAIMED,
        "none": bars["total"] - 2 * half * CLAIMED,
    }
    assert reader.get(every, params=whole).json()["total"] == half * CLAIMED
    recorded = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", recorded)
    took = {
        "open-counts with every bar": measure(lambda: reader.get(counts)),
        "open-counts of one bar, age 24h": measure(lambda: reader.get(counts, params={**whole, "age": "24h"})),
        "open-list of one bar": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1", **whole})),
        "open-all of one bar": measure(lambda: reader.get(every, params={**whole, "kind": "all"})),
        "open-counts by person": measure(lambda: reader.get(counts, params=mine)),
        "open-counts by person, age 24h": measure(lambda: reader.get(counts, params={**mine, "age": "24h"})),
        "open-list by person": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1", **mine})),
        "open-all by person": measure(lambda: reader.get(every, params=mine)),
    }
    snapshot = recorded.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner in ROUTES]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = {f"{route.method} {route.route}": route.largest * 1000 for route in snapshot.routes}
    written = maintain(desk, tasks)
    # the figures of the hub call inventory
    for name, values in took.items():
        print(f"{name}: {CALLS} requests, {figures(values)} ms at the client")
    at_hub = {name: round(ms, 1) for name, ms in hub.items() if name in ROUTES}
    print(f"at the hub, slowest per route in ms: {at_hub}")
    print(f"the slowest statement {longest.largest * 1000:.1f} ms ({longest.owner}: {longest.shape.text[:100]!r})")
    for name, values in written.items():
        print(f"maintenance, {name}: {len(values)} statements, {figures(values)} ms")
    assert snapshot.failures == 0
    over = {name: [round(ms, 1) for ms in values if ms >= BOUND_MS] for name, values in {**took, **written}.items()}
    assert not any(over.values()), over
    assert all(hub[route] < BOUND_MS for route in ROUTES), hub
    assert longest.largest * 1000 < BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
    # the same answer after every kind of maintenance, which ended where it began
    assert answered() == [half] * CLAIMED + [0] * (REPOS - CLAIMED)
