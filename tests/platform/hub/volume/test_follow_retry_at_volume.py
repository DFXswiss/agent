"""U-HUB-follow-retry-volume (ADR-1191, rule E-87; ADR-906 section 2): `POST /v1/tasks/{task}/follow/retry` answers
within the maximum, and so does every statement behind it, at every number of sub-tasks up to the most a parent holds
(`agent_hub.workitems.task_fields.CHILDREN_MAX`): the retry moves no sub-task, it writes the follow's row.

**The scene and the served hub** are those of `test_fields_subtasks_at_volume.py` (V39): topic `A` with `TASKS` tasks,
a story per count of `COUNTS` with that many sub-tasks, the whole database vacuumed and analyzed, and per cell a hub
served by uvicorn on a loopback port, started as production starts it, its jobs not running; every request signed and
sent over real HTTP, one at a time, measured by the hub's own figures (`agent_hub.http.timing`). A request or statement
over the maximum is reported and fails nothing (ADR-3753, `judge`); a failure of the hub's measurement fails the test.

**The cells**, each `FIRST` requests on the fresh hub and then `WARM` warm ones, per count:

- `retry`: the story moved to topic `B` once (its sub-tasks stay in `A`, the served hub runs no job), then before each
  request its follow is written `failed` (`attempts_exhausted`) on the test's own connection, not measured; the retry
  answers `running` with every sub-task pending - its `EXISTS` finds one at once;
- `retry-done`: the story back in `A`, so no sub-task is off its topic; the follow written `failed` before each
  request, and the retry ends it `done` in the request - its `EXISTS` reads every sub-task and finds none.

Marked `volume`: it runs alone, by hand (`-m volume`, CONTRIBUTING "Heavy test suites"); `AGENT_HUB_V39_TASKS`,
`AGENT_HUB_V39_WARM` and `AGENT_HUB_V39_COUNTS` change the scene and the cells for a shorter local run.
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.workitems.task_fields import CHILDREN_MAX
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume.test_fields_subtasks_at_volume import (
    COUNTS,
    FIRST,
    SESSION_REQUESTS,
    TASKS,
    WARM,
    Cell,
    build,
    judge,
    quiet_whole,
    served,
)

__all__ = ["desk", "fresh_state", "published", "world"]

LIMIT_SECONDS = 6 * 3600
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]

ROUTE = "/v1/tasks/{task}/follow/retry"
FAILED = (
    "UPDATE hub.task_follow SET state = 'failed', attempts = 5, finished_at = now(), reason = 'attempts_exhausted'"
    " WHERE task_id = %s"
)
"""A follow ended `failed` as the job ends it, written on the test's own connection before each request."""


def measure(
    client: httpx.Client,
    seed: psycopg.Connection[Any],
    story: str,
    *,
    name: str,
    count: int,
    state: str,
    monkeypatch: Any,
) -> Cell:
    cell = Cell(name, count, 200, "POST", ROUTE)
    for index in range(FIRST + WARM):
        seed.execute(FAILED, (story,))
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        response = client.post(f"/v1/tasks/{story}/follow/retry", json={})
        assert response.status_code == 200, f"{name}/{count}: {response.status_code} {response.text[:300]}"
        assert response.json()["follow"]["state"] == state, response.text
        cell.add(figures.snapshot(), index < FIRST)
    return cell


def test_a_retry_answers_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert max(COUNTS) <= CHILDREN_MAX
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    began = time.perf_counter()
    scene = build(desk, migrated_db)
    took = time.perf_counter() - began
    print(f"\nscene: {TASKS} copies in topic A, stories with {list(COUNTS)} sub-tasks, {took:.0f} s")
    quiet_whole(migrated_db)
    with psycopg.connect(migrated_db.writer_url) as connection:
        version = connection.execute("SHOW server_version").fetchone()
    print(f"PostgreSQL {version[0] if version else '?'}; {os.cpu_count()} CPUs")
    auth = desk.scene.writer.browser.auth
    found: list[Cell] = []
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as seed:
        for count in COUNTS:
            story = scene.stories[count]
            for name, target, state in (("retry", scene.topic_b, "running"), ("retry-done", scene.topic_a, "done")):
                with (
                    served(desk.hub, migrated_db) as origin,
                    httpx.Client(base_url=origin, auth=auth, timeout=60) as client,
                ):
                    moved = client.put(f"/v1/tasks/{story}/fields", json={"topic_id": target})
                    assert moved.status_code == 200, moved.text
                    cell = measure(client, seed, story, name=name, count=count, state=state, monkeypatch=monkeypatch)
                print(cell.line(), flush=True)
                found.append(cell)
    judge(found)
