"""U-HUB-tasks (ADR-906 section 6; work package WM-10): what a page of a workgroup's task list costs at the bounds of a
query, measured through its route over the large workgroup of `query_cost_scene` (40,000 tasks).

The trees are the worst ones of `test_query_cost.py`, which judges their answers in every test run; here each is asked
as a list, after the orders without a query with the filters of `ORDERED` (#4177). Every single request, the first one
too, stays below the maximum, measured around the hub app's whole ASGI stack (`Timer`, ADR-1191 section 2). In a file of
its own and marked `timing` (`tests/platform/pytest.ini`), so `scripts/measure_response_time.py` picks this test for the
route: it takes every test of a file with that mark for a measurement. The script enters the newest answer, the page of
200 tasks with the tree of `situation`; an earlier request over the bound fails the test and so the measuring run, which
names it.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Timer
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

SEEDED = ("hub.task", "hub.task_attention", "hub.task_link")
"""The tables `query_cost_scene.seed` fills, quieted before the first timed request (`tests/platform/hub/quiet.py`)."""

ORDERED: dict[str, dict[str, str]] = {
    "all": {},
    "low": {"urgency": "low"},
    "merge": {"situation": "merge"},
    "waiting": {"overview": "waiting"},
    "done": {"work_state": "done"},
    "nothing": {"state": "failed", "situation": "merge"},
}
"""The filters each order of the list is measured with: one that keeps every task, some that keep many, and one that
keeps none, for which an order read from its index passes every task."""


@pytest.mark.timing
def test_every_page_of_the_worst_trees_answers_within_the_maximum(
    seeded: tuple[Desk, large.Large],  # noqa: F811
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, scene = seeded
    quiet(migrated_db, *SEEDED)
    timer = Timer(desk.hub.app.middleware_stack)  # before the first request at this volume
    monkeypatch.setattr(desk.hub.app, "middleware_stack", timer)
    asked_for: list[str] = []

    def listed(name: str, tree: dict[str, Any], limit: int) -> int:
        asked_for.append(name)
        params = {"query": _text(tree), "limit": str(limit)}
        response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
        assert response.status_code == 200, (name, response.text)
        return len(response.json()["tasks"])

    by_handle = _leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": scene.hub_number}]})
    by_id = _leaf("task", "in", list={"fn": "linkedTasks", "args": [scene.hub_task]})
    empty = _leaf("situation", "empty")
    mixed = [by_handle, empty, _leaf("overview", "=", value="waiting"), {**by_id, "op": "not_in"}]
    small: list[tuple[str, dict[str, Any]]] = [
        ("linkedTasks by handle x50", {"where": {"or": [by_handle] * 50}}),
        ("linkedTasks by ID x50", {"where": {"or": [by_id] * 50}}),
        ("linkedTasks not in x50", {"where": {"and": [{**by_handle, "op": "not_in"}] * 50}}),
        ("situation empty x50", {"where": {"and": [empty] * 50}}),
        ("linkedTasks and situation x48", {"where": {"or": mixed * 12}}),
    ]
    for order in ("created", "activity", "urgency"):
        for name, narrowed in ORDERED.items():
            for limit in ("50", "200"):
                asked_for.append(f"{order}: {name}, {limit}")
                params = {"order": order, "limit": limit, **narrowed}
                response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
                assert response.status_code == 200, (order, name, response.text)
                assert (name == "nothing") == (response.json()["tasks"] == []), (order, name)
    for name, tree in small:
        assert listed(name, tree, 10) == 10, name
    for name, tree in _field_trees():
        listed(name, tree, 10)
    derived = _most(empty, "or")
    full: list[tuple[str, dict[str, Any]]] = [
        ("order", {"order": ORDER}),
        ("order and linkedTasks", {"where": {"or": [by_handle] * 50}, "order": ORDER}),
        ("order and situation", {**derived, "order": ORDER}),
        ("list and situation", derived),
    ]
    for name, tree in full:
        assert listed(name, tree, 200) == 200, name
    taken = sorted(zip(timer.seen, asked_for, strict=True), reverse=True)
    print("ms, the slowest:", [(round(seconds * 1000, 1), name) for seconds, name in taken[:5]])  # the measurement
    print("requests:", len(taken), "total seconds:", round(sum(timer.seen), 1))
    late = [f"{name}: {seconds * 1000:.1f} ms" for seconds, name in taken if seconds >= BOUND_SECONDS]
    assert not late, late
