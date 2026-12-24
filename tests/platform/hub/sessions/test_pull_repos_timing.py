"""U-HUB-sessions (timing, rule E-87, ADR-1191 sections 1 and 6; contracts/changes/PULL-REPOS.md): the one statement of
`pull_repos` in `GET /v1/device/state` (`agent_hub.sessions.device_state._pull_repos` with
`agent_hub.sessions.pull_repos.of_tasks`, hub call inventory V1) costs a few milliseconds for every single run, on a
real PostgreSQL; the whole call is measured by `test_device_state_timing.py`.

Volume: the seed of the core pull requests' own timing tests
(`tests/platform/hub/pulls/routes/test_pulls_read_timing.py` `SEED`: 50 repositories with 1,000 open pull requests
each, about 303,000 task links of 2,000 tasks, every pull request whose number is not a multiple of 50 with a
responsible task), far more open pull requests per task than production holds.
Two scenes, each run `RUNS` times after one warm run:

- `device_30`: the statement for the tasks of 30 main sessions, each responsible for open pull requests in many
  repositories;
- `device_20000`: the read of the device state for 20,000 listed main sessions (the largest device of
  `test_device_state_timing.py`, scene `original`) of the 2,000 seeded tasks and 18,000 tasks without a pull request,
  of which `TO_START` are still to start and `PROMPTED` rest with a prompt of the answer, the rest at rest: only those
  50 are read (`pull_repos.starting`).

The read of the 2,000 seeded tasks alone took a median of 62 ms and at most 94 ms; the bound of a few milliseconds
(`FEW_S`) holds the read to the sessions it starts. The plan of each scene reads the partial index
`core_pull_open_responsible` (no sequential read of `hub.core_pull`); the plan and the figures are printed. Marked
`timing`: CI runs it without the coverage tracer (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.sessions import device_state, pull_repos
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, SEEDED
from tests.platform.hub.pulls.timing_links import TASKS
from tests.platform.hub.quiet import quiet
from tests.platform.hub.sessions.test_device_state import org_desk

RUNS = 50
FEW_S = 0.010
"""Every single run: a small part of the call's 100 ms (ADR-1191 section 1), which the call's other statements share."""
INDEX = "core_pull_open_responsible"
LISTED = 20_000
TO_START, PROMPTED = 30, 20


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
def test_the_pull_repos_of_a_device_are_read_in_a_few_milliseconds(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], scene: str
) -> None:
    desk = org_desk(world)
    values = {"org": desk.org, "user": desk.scene.writer.id, "now": desk.hub.clock()}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *dict.fromkeys(SEEDED))
    seeded = [_task(number) for number in range(1, TASKS + 1)]
    if scene == "device_30":
        mains = [_main(task, "requested") for task in seeded[:30]]
    else:
        # every seeded task listed, the sessions to start and the prompted ones spread over them
        tasks = seeded + [new_id() for _ in range(LISTED - TASKS)]
        mains = [_main(task, _state(index)) for index, task in enumerate(tasks)]
    prompted = {item["session_id"] for item in mains[TO_START * 7 :: 97][:PROMPTED]} if scene != "device_30" else set()
    read = [
        item["task_id"] for item in mains if pull_repos.starting(item["state"], prompted=item["session_id"] in prompted)
    ]
    with desk.hub.pool.connection() as conn:
        request = SimpleNamespace(connection=conn)
        device_state._pull_repos(request, mains, prompted)  # warm
        found = {item["session_id"]: item["pull_repos"] for item in mains if "pull_repos" in item}
        plan = _plan(conn, sorted(set(read)))
        seconds = []
        for _ in range(RUNS):
            for item in mains:
                item.pop("pull_repos", None)
            started = time.perf_counter()
            device_state._pull_repos(request, mains, prompted)
            seconds.append(time.perf_counter() - started)
            assert {item["session_id"]: item["pull_repos"] for item in mains if "pull_repos" in item} == found
    named = sum(len(repos) for repos in found.values())
    ordered = sorted(seconds)
    print(
        f"pull_repos {scene}: {len(mains)} listed main sessions, {len(read)} read, {len(found)} named"
        f" {named} repositories; runs={RUNS} median_ms={ordered[RUNS // 2] * 1000:.2f} max_ms={ordered[-1] * 1000:.2f}"
        f"\nplan: {json.dumps(plan)}"
    )
    assert len(read) == (30 if scene == "device_30" else TO_START + PROMPTED), len(read)
    assert found, "the seed gave no task to start an open pull request"
    assert all(1 <= len(repos) <= pull_repos.MAX_REPOS for repos in found.values())
    nodes = _nodes(plan)
    assert any(node.get("Index Name") == INDEX for node in nodes), plan
    assert not any(
        node.get("Node Type") == "Seq Scan" and node.get("Relation Name") == "core_pull" for node in nodes
    ), plan
    over = [round(value * 1000, 2) for value in seconds if value >= FEW_S]
    assert not over, {f"pull_repos {scene}": over}


def _main(task: str, state: str) -> dict[str, Any]:
    """A main session's entry of the device state, as far as `_pull_repos` reads it."""
    return {"session_id": new_id(), "task_id": task, "state": state, "depth": 0}


def _state(index: int) -> str:
    """The first `TO_START` of every seventh listed session are still to start; the others rest (`idle` or
    `suspended`)."""
    if index % 7 == 0 and index // 7 < TO_START:
        return "requested"
    return "idle" if index % 2 else "suspended"
