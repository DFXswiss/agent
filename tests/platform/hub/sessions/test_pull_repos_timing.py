"""U-HUB-sessions (timing, rule E-87, ADR-1191 sections 1 and 6; contracts/changes/PULL-REPOS.md): the one statement of
`pull_repos` in `GET /v1/device/state` (`agent_hub.sessions.pull_repos.of_tasks`, hub call inventory V1) answers within
100 ms for every single run, on a real PostgreSQL.

Volume: the seed of the core pull requests' own timing tests
(`tests/platform/hub/pulls/routes/test_pulls_read_timing.py` `SEED`: 50 repositories with 1,000 open pull requests
each, about 303,000 task links of 2,000 tasks, every pull request whose number is not a multiple of 50 with a
responsible task), far more open pull requests per task than production holds.
Two scenes, each run `RUNS` times after one warm run:

- `device_30`: the tasks of 30 listed main sessions, each responsible for open pull requests in many repositories;
- `device_20000`: the 2,000 seeded tasks and 18,000 tasks without a pull request, the listed main sessions of the
  largest device of `test_device_state_timing.py` (scene `original`).

The plan of `device_30` reads the partial index `core_pull_open_responsible` (no sequential read of `hub.core_pull`);
the plan of each scene and its figures are printed. Marked `timing`: CI runs it without the coverage tracer
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import json
import time
from typing import Any

import psycopg
import pytest

from agent_hub.sessions import pull_repos
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, SEEDED
from tests.platform.hub.pulls.timing_links import TASKS
from tests.platform.hub.quiet import quiet
from tests.platform.hub.sessions.test_device_state import org_desk

RUNS = 50
BOUND_S = 0.100
"""ADR-1191 section 1: every single run within 100 ms."""
INDEX = "core_pull_open_responsible"


def _task(number: int) -> str:
    """The ID of the seeded task `number` (`tests/platform/hub/pulls/timing_links._task`)."""
    return f"01a2742f-{number:04x}-7000-8000-{number:012x}"


def _plan(conn: psycopg.Connection[Any], tasks: list[str]) -> Any:
    row = conn.execute("EXPLAIN (FORMAT JSON) " + pull_repos.OPEN_PULL_REPOS, (tasks,)).fetchone()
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


@pytest.mark.timing
@pytest.mark.timeout(1800)
@pytest.mark.parametrize("scene", ["device_30", "device_20000"])
def test_the_pull_repos_of_a_device_are_read_within_100_ms(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], scene: str
) -> None:
    desk = org_desk(world)
    values = {"org": desk.org, "user": desk.scene.writer.id, "now": desk.hub.clock()}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *dict.fromkeys(SEEDED))
    seeded = [_task(number) for number in range(1, TASKS + 1)]
    tasks = seeded[:30] if scene == "device_30" else seeded + [new_id() for _ in range(20_000 - TASKS)]
    with desk.hub.pool.connection() as conn:
        found = pull_repos.of_tasks(conn, tasks)  # warm
        plan = _plan(conn, tasks)
        seconds = []
        for _ in range(RUNS):
            started = time.perf_counter()
            assert pull_repos.of_tasks(conn, tasks) == found
            seconds.append(time.perf_counter() - started)
    named = sum(len(repos) for repos in found.values())
    ordered = sorted(seconds)
    print(
        f"pull_repos {scene}: {len(tasks)} tasks, {len(found)} with open pull requests, {named} repositories;"
        f" runs={RUNS} median_ms={ordered[RUNS // 2] * 1000:.2f} max_ms={ordered[-1] * 1000:.2f}"
        f"\nplan: {json.dumps(plan)}"
    )
    assert found, "the seed gave no task an open pull request"
    assert all(1 <= len(repos) <= pull_repos.MAX_REPOS for repos in found.values())
    if scene == "device_30":
        nodes = _nodes(plan)
        assert any(node.get("Index Name") == INDEX for node in nodes), plan
        assert not any(
            node.get("Node Type") == "Seq Scan" and node.get("Relation Name") == "core_pull" for node in nodes
        ), plan
    over = [round(value * 1000, 1) for value in seconds if value >= BOUND_S]
    assert not over, {f"pull_repos {scene}": over}
