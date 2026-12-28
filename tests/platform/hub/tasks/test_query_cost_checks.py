"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the derived codes over a seeded workgroup, and the safety net
over the large workgroup of `tests/platform/hub/tasks/test_query_cost.py` (its module docstring), in a file of their own
so each file fits a part of the job `timing` (`scripts/affected_tests.py` `TIMING_SECONDS`). The seed is
`query_cost_scene.seed`; the fixture of the large workgroup and the helpers are those of `test_query_cost.py`. Only the
test of the safety net is marked `timing` (`tests/platform/pytest.ini`): it needs a statement that takes longer than its
bound."""

from __future__ import annotations

import pytest

from agent_hub.attention.derive import overview_of, situation_of
from agent_hub.http import limits
from agent_hub.tasks import query, query_fields
from tests.platform.hub import statement_budget
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_query_cost import (
    SOURCE,
    _leaf,
    _most,
    _text,
    seeded,  # noqa: F401 - the fixture of test_query_cost.py
)

TASKS = large.LINKS + 1
"""The tasks of the workgroup `every_record`: the fewest the seed makes with its links, still 200 blocks of five for the
situations it gives by block."""


@pytest.fixture
def every_record(desk: Desk) -> Desk:
    """A workgroup of `TASKS` tasks with every situation, closed tasks and tasks without a record. The seed is the
    test's own SQL, run as marked fixture setup (`tests/platform/hub/statement_budget.py`), no hub work."""
    writer = desk.scene.writer
    events = [desk.scene.wg_event(writer, "task.meta", task=SOURCE, scope_id=desk.wg, wg=desk.wg)]
    created = writer.browser.post("/v1/tasks", json={"task_id": SOURCE, "wg_id": desk.wg, "events": events})
    assert created.status_code == 200, created.text
    with statement_budget.fixture_setup("every_record"):
        large.seed(desk, SOURCE, TASKS)
    return desk


def test_the_derived_codes_are_what_the_attention_record_says(every_record: Desk) -> None:
    """`ATTENTION` of the tasks' query fields answers for every record of the seeded workgroup - every situation,
    closed tasks, tasks without a record - the overview and the situation that `overview_of` and `situation_of`
    derive from it."""
    desk = every_record
    alias, select = query_fields.ATTENTION
    rows = desk.rows(
        f"SELECT a.category, a.reason, {alias}.situation, {alias}.overview, count(*) FROM hub.task t"
        f" LEFT JOIN hub.task_attention a ON a.task_id = t.id LEFT JOIN LATERAL ({select}) {alias} ON TRUE"
        " GROUP BY 1, 2, 3, 4"
    )
    seen = set()
    for category, reason, situation, overview, _count in rows:
        if category is None:
            assert (situation, overview) == (None, None)
            continue
        assert (situation, overview) == (situation_of(category, reason), overview_of(category, reason)), (
            category,
            reason,
        )
        seen.add(situation)
    assert seen == {*query.registered()["situation"].codes, None}


@pytest.mark.timing
def test_a_statement_of_the_worst_trees_over_its_time_is_refused(
    seeded: tuple[Desk, large.Large],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The safety net with a real statement: with a millisecond for a statement over the large workgroup the
    counters and the list are refused as too expensive, and the next request - with the time of the hub - is
    answered on the same connections."""
    desk, scene = seeded
    writer = desk.scene.writer
    tree = _text(_most(_leaf("situation", "empty"), "or"))
    monkeypatch.setattr(query, "STATEMENT_TIMEOUT_MS", 1)
    for _round in range(12):
        counted = writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts", params={"query": tree, "group": "topic"})
        assert (counted.status_code, counted.json()["error"]) == (413, "quota_exceeded"), counted.text
        assert counted.json()["detail"] == {"quota": {"scope": "query", "limit": 1, "used": 1}}
    monkeypatch.undo()
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)
    for _round in range(12):
        again = writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts", params={"query": tree})
        assert again.status_code == 200, again.text
        assert 0 < again.json()["total"] < scene.tasks
