"""U-HUB-sessions (timing, rule E-87, ADR-1191 sections 1 and 6; contracts/changes/PULL-REPOS.md): the one statement of
`pull_repos` in `GET /v1/device/state` (`agent_hub.sessions.device_state._pull_repos` with
`agent_hub.sessions.pull_repos.of_tasks`, hub call inventory V1) costs a few milliseconds for every single run, on a
real PostgreSQL; the whole call is measured by `test_device_state_timing.py`.

The statement is driven from the open pull requests of the listed sessions' organizations, so its cost follows their
number, not the number of sessions. The volume: `LISTED` listed main sessions of as many tasks of one organization,
every state of rest among them (the largest device of `test_device_state_timing.py`), `REPOS` core repositories, and
open core pull requests each created by one of the listed tasks, beside merged and closed ones that the statement never
reads (`FINISHED` per open one). Two scenes, each run `RUNS` times after one warm run:

- `open_500`: 500 open core pull requests, the order of the hundreds the core organization holds;
- `open_5000`: ten times as many, the margin.

Reading per task cost a median of 62 ms and at most 94 ms at 20,000 sessions; the bounds of a few milliseconds
(`FEW_S` for every run, `MEDIAN_S` for the median) hold the statement to the open pull requests. The plan of each scene
reads no `hub.core_pull` sequentially; the plan and the figures are printed. The test marked `timing` holds the
bounds. The test of every run (ADR-3753) reads the same answer and the same plan for `FEW_LISTED` listed sessions and
`FEW_PULLS` open pull requests and judges no time."""

from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_hub.device.state import StateRequest
from agent_hub.http import maximum
from agent_hub.sessions import device_state, pull_repos
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.sessions.test_device_state import org_desk

RUNS = 50
FEW_S = maximum.of_seconds("GET /v1/device/state") / 5
"""Every single run: a fifth of the call's maximum (ADR-1191 section 1), which the call's other statements share; the
statement and the pass over the listed sessions' entries together, on one core."""
MEDIAN_S = 0.010
"""The median of the runs: the typical cost, apart from a pause of the scheduler or the collector of one run."""
LISTED = 20_000
FEW_LISTED = 2_000
FEW_PULLS = 500
REPOS = 20
FINISHED = 10
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
STATES = ("suspended", "idle", "working", "requested", "resuming")


def _task(number: str) -> str:
    """The ID of the listed task `number` (1 to `LISTED`)."""
    return f"('01a2742f-' || lpad(to_hex({number}), 4, '0') || '-7000-8000-' || lpad(to_hex({number}), 12, '0'))::uuid"


def _task_id(number: int) -> str:
    return f"01a2742f-{number:04x}-7000-8000-{number:012x}"


SEED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {_task("t")}, %(org)s, %(org)s, %(org)s, 'working', %(now)s, %(now)s, %(now)s
FROM generate_series(1, %(listed)s) t;
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, r.a[1 + n %% cardinality(r.a)], n, {_task("1 + (n * 37) %% %(listed)s")}, {V7}, 'created',
  'operation', %(now)s
FROM (SELECT array_agg(id ORDER BY id) AS a FROM hub.core_repo WHERE org_id = %(org)s) r,
  generate_series(1, %(pulls)s * (1 + {FINISHED})) n;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, x.org_id, x.repo_id, x.number, 'Pull ' || x.number, 'author', true,
  CASE WHEN x.number <= %(pulls)s THEN 'open' WHEN x.number %% 2 = 0 THEN 'merged' ELSE 'closed' END,
  'develop', 'feature-' || x.number, repeat('b', 40), %(now)s, %(now)s,
  CASE WHEN x.number > %(pulls)s AND x.number %% 2 = 0 THEN %(now)s::timestamptz END,
  CASE WHEN x.number > %(pulls)s THEN %(now)s::timestamptz END, 'draft', false, false, false, %(now)s, 'reconcile'
FROM hub.core_pull_task x WHERE x.org_id = %(org)s
"""
"""The tasks, repositories, links and pull requests (module docstring); the links first, so each pull request's insert
takes its responsible task from its link (the trigger of `20261222190503_core_pull_responsible_task`)."""
SEEDED = ("hub.task", "hub.core_repo", "hub.core_pull_task", "hub.core_pull")


def _plan(conn: psycopg.Connection[Any], orgs: list[str]) -> Any:
    row = conn.execute("EXPLAIN (FORMAT JSON) " + pull_repos.OPEN_PULL_REPOS, (orgs,)).fetchone()
    assert row is not None
    return row[0]


def _nodes(node: Any) -> list[dict[str, Any]]:
    """Every node of a JSON plan."""
    if isinstance(node, list):
        return [found for item in node for found in _nodes(item)]
    if not isinstance(node, dict):
        return []
    inner = node.get("Plan", None)
    own = [] if inner is not None else [node]
    children = [inner] if inner is not None else node.get("Plans", [])
    return own + [found for child in children for found in _nodes(child)]


def _named(
    world: World, database: HubDatabase, owner: psycopg.Connection[Any], pulls: int, *, listed: int, runs: int
) -> list[float]:
    """`runs` reads of the repositories of `listed` main sessions beside `pulls` open pull requests, judged by their
    answer and their plan; the seconds of each read."""
    desk = org_desk(world)
    values = {"org": desk.org, "now": desk.hub.clock(), "pulls": pulls, "listed": listed}
    with owner.transaction():
        owner.execute("SET LOCAL agent_hub.restoring = 'on'")  # no lock per task (the migration's header)
        for statement in SEED.split(";"):
            owner.execute(statement, values)
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(database, *SEEDED)
    mains: list[dict[str, Any]] = [
        {"session_id": new_id(), "task_id": _task_id(n), "org_id": desk.org, "state": STATES[n % len(STATES)]}
        for n in range(1, listed + 1)
    ]
    with desk.hub.pool.connection() as conn:
        request = cast(StateRequest, SimpleNamespace(connection=conn))  # the provider reads only the connection
        device_state._pull_repos(request, mains)  # warm
        found = {item["session_id"]: item["pull_repos"] for item in mains if "pull_repos" in item}
        listing = "SELECT full_name FROM hub.core_repo WHERE org_id = %s ORDER BY id"  # the order of the seed's array
        repos_of_org = [str(row[0]) for row in conn.execute(listing, (desk.org,)).fetchall()]
        plan = _plan(conn, [desk.org])
        seconds = []
        for _ in range(runs):
            for item in mains:
                item.pop("pull_repos", None)
            started = time.perf_counter()
            device_state._pull_repos(request, mains)
            seconds.append(time.perf_counter() - started)
            assert {item["session_id"]: item["pull_repos"] for item in mains if "pull_repos" in item} == found
    named = sum(len(repos) for repos in found.values())
    resting = sum(1 for item in mains if "pull_repos" in item and item["state"] in {"suspended", "idle"})
    ordered = sorted(seconds)
    print(
        f"pull_repos open_{pulls}: {len(mains)} listed main sessions, {len(found)} named {named} repositories"
        f" ({resting} of them at rest); runs={runs} median_ms={ordered[runs // 2] * 1000:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f}\nplan: {json.dumps(plan)}"
    )
    assert len(repos_of_org) == REPOS
    # each session names the repositories of the open pull requests the seed gave its task, and no other session any
    expected: dict[str, set[str]] = {}
    for n in range(1, pulls + 1):
        session = str(mains[(n * 37) % listed]["session_id"])  # of the task `1 + (n * 37) % listed`
        expected.setdefault(session, set()).add(repos_of_org[n % REPOS])
    assert found == {session: sorted(repos) for session, repos in expected.items()}
    assert len(found) == len({1 + (n * 37) % listed for n in range(1, pulls + 1)}), len(found)
    assert resting, "no session at rest named its repositories"
    assert all(1 <= len(repos) <= pull_repos.MAX_REPOS for repos in found.values())
    # only the index of the open pull requests with a task: never the ended ones, never a walk without its condition
    scans = [node for node in _nodes(plan) if node.get("Relation Name") == "core_pull"]
    assert [node.get("Index Name") for node in scans] == ["core_pull_open_responsible"], plan
    assert "(responsible_task IS NOT NULL)" in scans[0].get("Index Cond", ""), plan
    return seconds


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_the_pull_repos_name_the_open_pull_requests_of_the_listed_sessions_and_read_them_by_an_index(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _named(world, migrated_db, owner, FEW_PULLS, listed=FEW_LISTED, runs=1)


@pytest.mark.timing
@pytest.mark.timeout(1800)
@pytest.mark.parametrize("pulls", [500, 5000], ids=["open_500", "open_5000"])
def test_the_pull_repos_of_a_device_are_read_in_a_few_milliseconds(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], pulls: int
) -> None:
    seconds = _named(world, migrated_db, owner, pulls, listed=LISTED, runs=RUNS)
    over = [round(value * 1000, 2) for value in seconds if value >= FEW_S]
    assert not over, {f"pull_repos open_{pulls}": over}
    median = sorted(seconds)[RUNS // 2]
    assert median < MEDIAN_S, {f"pull_repos open_{pulls} median": median}
