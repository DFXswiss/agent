"""U-HUB-contexts (LISTS-TOOK-PART, LISTS-CI-RUNS, timing; ADR-1191 section 6): one page of the tasks that took part in
a pull request and one page of the CI runs of a task answer within 100 ms at a volume above production's
(`tests/platform/hub/contexts/lists_volume.py`), every single call of them and every statement: the bound is the slowest
call, not a percentile. Each call is a member's signed request through the hub app; the client's contract validation is
not part of the measured time."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import ci_runs, took_part
from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts import lists_volume as volume
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.contexts.test_pr_involvement import (  # the fixtures by name, as pytest finds them here
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.contexts.test_pr_who import ROUTE
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

CALLS = 60
BOUND_MS = 100.0


def measure(
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    paths: dict[str, str],
    owner: str,
) -> dict[str, Any]:
    """The answer of each path; every call and every statement of the route `owner` is held to the bound."""
    # the test measures the reads, not the rate limit of one browser session (`agent_hub.http.limits`)
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100 * CALLS)
    answers, slow = {}, {}
    for name, path in paths.items():
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        took = []
        for _ in range(CALLS):
            started = time.perf_counter()
            response = ops.scene.reader.browser.get(path, extensions=NOT_CONTRACT)
            took.append((time.perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text
        answers[name] = response.json()
        statement = max(item.largest * 1000 for item in figures.snapshot().statements if owner in item.owner)
        print(f"ms {name}: max {max(took):.1f}, median {sorted(took)[CALLS // 2]:.1f}, statement {statement:.1f}")
        if max(took) >= BOUND_MS or statement >= BOUND_MS:
            slow[name] = (max(took), statement)
    assert slow == {}
    return answers


@pytest.mark.timing
def test_every_page_of_the_tasks_of_a_pull_request_stays_below_100_ms(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _session = ops.session()
    volume.took_part(owner, source)
    quiet(migrated_db, "hub.task", "hub.session", "hub.pr_involvement")
    wg = ops.scene.wg
    base = f"/v1/workgroups/{wg}/pr-involvement/1/"
    counted, large = base + volume.COUNTED_TAG, base + volume.LARGE_TAG
    first = ops.scene.reader.browser.get(counted, params={"limit": "20"}, extensions=NOT_CONTRACT).json()
    places = "&".join(f"at={wg}.{epoch}.{volume.COUNTED_TAG}" for epoch in range(1, 21))
    found = measure(
        ops,
        monkeypatch,
        {
            "the largest page": f"{counted}?limit={took_part.PAGE_MAX}",
            "the next page": f"{counted}?limit={took_part.PAGE_MAX}&before={first['next_before']}",
            "more tasks than are counted": f"{large}?limit={took_part.PAGE_MAX}",
            "across 20 epochs": f"{ROUTE}?{places}&limit={took_part.PAGE_MAX}",
        },
        "pr-involvement",
    )
    assert {name: answer["total"] for name, answer in found.items()} == {
        "the largest page": volume.COUNTED,
        "the next page": volume.COUNTED,
        "more tasks than are counted": None,
        "across 20 epochs": volume.COUNTED,
    }
    exact = owner.execute(
        "SELECT task_id::text FROM hub.pr_involvement WHERE wg_id = %s AND tag = %s GROUP BY task_id"
        " ORDER BY max(at) DESC, task_id DESC LIMIT %s",
        (wg, volume.COUNTED_TAG, 2 * took_part.PAGE_MAX),
    ).fetchall()
    pages = [item["task_id"] for name in ("the largest page", "the next page") for item in found[name]["tasks"]]
    assert pages == [row[0] for row in exact]


@pytest.mark.timing
def test_every_page_of_the_ci_runs_of_a_task_stays_below_100_ms(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _session = ops.session()
    volume.ci_events(owner, source, ops.device.id)
    quiet(migrated_db, "hub.task", "hub.event")
    base = f"/v1/tasks/{source}/ci-runs"
    first = ops.scene.reader.browser.get(base, params={"limit": "20"}, extensions=NOT_CONTRACT).json()
    largest = f"{base}?limit={ci_runs.PAGE_MAX}&events={ci_runs.EVENTS_MAX}"
    found = measure(
        ops,
        monkeypatch,
        {
            "the default page": base,
            "the largest page": largest,
            "the next page": f"{largest}&before={first['next_before']}",
        },
        "ci-runs",
    )
    for answer in found.values():
        assert answer["total"] == ci_runs.RUNS_COUNTED + 1
        assert all(run["events_total"] == volume.EVENTS_PER_RUN for run in answer["runs"])
    assert found["the next page"]["runs"][0]["run"] < first["runs"][-1]["run"]
