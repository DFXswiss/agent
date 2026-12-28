"""U-HUB-tasks (ADR-906 section 6; work package WM-10): what a page of a workgroup's task list costs at the bounds of a
query, measured through its route over the large workgroup of `query_cost_scene` (40,000 tasks).

The trees are the worst ones of `test_query_cost.py`, which judges their answers in every test run; here each is asked
as a list, and each request stays below `BUDGET`. In a file of its own and marked `timing`
(`tests/platform/pytest.ini`), so `scripts/measure_response_time.py` picks this test for the route: it takes every test
of a file with that mark for a measurement. The last request is the page of 200 tasks with the tree of `situation`,
because the script enters the newest answer.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_query_cost import (
    ORDER,
    _field_trees,
    _leaf,
    _most,
    _text,
    seeded,  # noqa: F401 - the fixture of test_query_cost.py
)

BUDGET = 5.0
"""Seconds one request of the worst trees may take, the bound these trees had until ADR-3753. The rule of 100 ms
(ADR-1191) is judged by the row of the route, and for each statement by the guard of a measuring run."""
SEEDED = ("hub.task", "hub.task_attention", "hub.task_link")
"""The tables `query_cost_scene.seed` fills, quieted before the first timed request (`tests/platform/hub/quiet.py`)."""


@pytest.mark.timing
def test_a_page_of_the_worst_trees_stays_in_its_budget(
    seeded: tuple[Desk, large.Large],  # noqa: F811
    migrated_db: HubDatabase,
) -> None:
    desk, scene = seeded
    quiet(migrated_db, *SEEDED)
    taken: list[tuple[float, str]] = []

    def listed(name: str, tree: dict[str, Any], limit: int) -> int:
        params = {"query": _text(tree), "limit": str(limit)}
        started = time.perf_counter()
        response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
        taken.append((time.perf_counter() - started, name))
        assert response.status_code == 200, (name, response.text)
        return len(response.json()["tasks"])

    by_handle = _leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": scene.hub_number}]})
    by_id = _leaf("task", "in", list={"fn": "linkedTasks", "args": [scene.hub_task]})
    empty = _leaf("situation", "empty")
    mixed = [by_handle, empty, _leaf("overview", "=", value="waiting"), {**by_id, "op": "not_in"}]
    for name, tree in (
        ("linkedTasks by handle x50", {"where": {"or": [by_handle] * 50}}),
        ("linkedTasks by ID x50", {"where": {"or": [by_id] * 50}}),
        ("linkedTasks not in x50", {"where": {"and": [{**by_handle, "op": "not_in"}] * 50}}),
        ("situation empty x50", {"where": {"and": [empty] * 50}}),
        ("linkedTasks and situation x48", {"where": {"or": mixed * 12}}),
    ):
        assert listed(name, tree, 10) == 10, name
    for name, tree in _field_trees():
        listed(name, tree, 10)
    derived = _most(empty, "or")
    for name, tree in (
        ("order", {"order": ORDER}),
        ("order and linkedTasks", {"where": {"or": [by_handle] * 50}, "order": ORDER}),
        ("order and situation", {**derived, "order": ORDER}),
        ("list and situation", derived),
    ):
        assert listed(name, tree, 200) == 200, name
    slowest = sorted(taken, reverse=True)[:5]
    print("slowest:", [(round(seconds, 3), name) for seconds, name in slowest])  # the measurement
    print("requests:", len(taken), "total seconds:", round(sum(seconds for seconds, _name in taken), 1))
    assert slowest[0][0] < BUDGET, slowest
