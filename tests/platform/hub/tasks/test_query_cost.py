"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the statement of a query at the bounds.

The bounds of a tree - its text, its depth, its clauses, the values of a list - bound what a request may ask, not
what the database does for it. This suite seeds a workgroup of `TASKS` tasks (`query_cost_scene`: every situation, many
topics and people, one task with as many links as a task holds) and runs the worst trees the bounds allow through the
real routes on PostgreSQL:

- per field and operator the largest tree of that clause that fits the parameter - fifty clauses, or as many values
  per list as the text holds -, under `or`, under `and` and under `not`;
- the list function `linkedTasks` by handle and by ID, in and not in, fifty times;
- the fields derived from the attention record (`overview`, `situation`) fifty times, and mixed with list
  functions;
- the grouped counts and the order by three fields over such a tree;
- the list of the organization (`GET /v1/orgs/{org}/tasks`) with each of these trees that has no order: its total is
  the counters' total up to its bound.

Each request is answered and selects the tasks it names. The plan of the statement is asserted as well: no sub-select of
it is run once per task - before the statements were bounded, fifty clauses of `linkedTasks` by handle took 104 s over
40,000 tasks and fifty of `situation` 12 s. No test here judges a time (ADR-3753).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention.derive import SITUATIONS
from agent_hub.http import limits
from agent_hub.tasks import kept, query, read
from agent_hub.tasks.query import Reader
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk, settle_counts

TASKS = kept.PRESENT_MAX + 1_000
"""The tasks of the workgroup `worst`: more than the counters count without the hub's kept counts, and more than the
organization's list counts for its total (`read.ORG_TOTAL_MAX`)."""
SOURCE = "0193a000-0000-7000-8000-00000000c001"
ORDER = [{"field": "priority", "dir": "desc"}, {"field": "closed", "dir": "asc"}, {"field": "updated", "dir": "desc"}]


def _leaf(field: str, op: str, **more: Any) -> dict[str, Any]:
    return {"field": field, "op": op, **more}


def _text(tree: dict[str, Any]) -> str:
    return json.dumps(tree, separators=(",", ":"))


def _most(one: dict[str, Any], joiner: str) -> dict[str, Any]:
    """The largest tree of copies of `one` the bounds allow: `MAX_LEAVES` clauses within `MAX_TEXT` characters."""
    count = query.MAX_LEAVES
    while len(_text({"where": {joiner: [one] * count}})) > query.MAX_TEXT:
        count -= 1
    return {"where": {joiner: [one] * count}}


def _widest(name: str, op: str, kind: str, clauses: int) -> dict[str, Any]:
    """`clauses` clauses of a list with as many values each as the text holds (at most `MAX_VALUES`)."""
    count = query.MAX_VALUES
    while True:
        tree = {"where": {"or": [_leaf(name, op, values=large.values_of(kind, count))] * clauses}}
        if len(_text(tree)) <= query.MAX_TEXT:
            return tree
        count -= 1


def _field_trees() -> list[tuple[str, dict[str, Any]]]:
    """Per registered field and operator the worst trees of that clause."""
    found: list[tuple[str, dict[str, Any]]] = []
    for name, entry in query.registered().items():
        for op in query.operators(entry):
            if op in (query.IN, query.NOT_IN) and entry.kind != query.CODE:
                found += [(f"{name} {op} x{count}", _widest(name, op, entry.kind, count)) for count in (50, 12, 4)]
                continue
            if op in (query.EMPTY, query.NOT_EMPTY):
                one = _leaf(name, op)
            elif entry.kind == query.CODE:
                codes = list(entry.codes)
                one = (
                    _leaf(name, op, values=codes)
                    if op in (query.IN, query.NOT_IN)
                    else _leaf(name, op, value=codes[-1])
                )
            elif entry.kind in (query.TIME, query.DAY):
                one = _leaf(name, op, value="2026-12-11")
            else:
                one = _leaf(name, op, value=large.values_of(entry.kind, 1)[0])
            found += [(f"{name} {op} {joiner}", _most(one, joiner)) for joiner in ("or", "and")]
            found.append((f"{name} {op} not", {"where": {"not": _most(one, "or")["where"]}}))
    return found


def _lists_beside_derived(
    asked: Callable[..., Any], scene: large.Large, by_handle: dict[str, Any], without: int
) -> None:
    """A list function next to a derived field under `not` and in nested groups, and distinct list functions next to
    one: the lists stay one hashed sub-select of the statement, never one inside the sub-select per task (ADR-1191:
    such trees took 265 ms and, in a nested group, up to 3.8 s). `without` is the count of `situation empty`."""
    empty, todo = _leaf("situation", "empty"), _leaf("status", "=", value="todo")
    either = {"or": [by_handle, empty]}
    anyone = asked("linkedTasks or situation", {"where": either})["total"]
    assert max(large.LINKS, without) < anyone <= large.LINKS + without
    assert asked("not (linkedTasks or situation)", {"where": {"not": either}})["total"] == scene.tasks + 1 - anyone
    nested = asked("(linkedTasks or situation) and status", {"where": {"and": [either, todo]}})["total"]
    assert 0 < nested < anyone
    # the task with the links and 48 of its linked tasks: as many distinct lists as fit beside the derived clause;
    # each of the 48 is linked to the task with the links, which has no situation, so they add no task
    refs = large.values_of("task", query.MAX_LEAVES - 1)
    distinct = [_leaf("task", "in", list={"fn": "linkedTasks", "args": [ref]}) for ref in refs]
    spread = {"or": [*distinct, empty]}
    assert asked("49 distinct linkedTasks or situation", {"where": spread})["total"] == anyone
    spread_out = {"and": [*({**leaf, "op": "not_in"} for leaf in distinct), _leaf("situation", "not_empty")]}
    assert (
        asked("49 distinct linkedTasks not in and situation", {"where": spread_out})["total"]
        == scene.tasks + 1 - anyone
    )
    # few tasks match, and none by its record: the list of the organization finds them by what is asked beside it
    # (`query.required_of`), as one test of the lists
    few = {"or": [*distinct, _leaf("situation", "not_in", values=list(SITUATIONS))]}
    total = asked("49 distinct linkedTasks or a situation no task has", {"where": few})["total"]
    assert total == large.LINKS + 1 <= read.ORG_TOTAL_MAX
    nested_spread = {"not": {"and": [{"or": [*distinct[1:], empty]}, todo]}}
    assert asked("not ((48 distinct linkedTasks or situation) and status)", {"where": nested_spread})["total"] > 0
    either_side = {"or": [todo, _leaf("overview", "=", value="waiting")]}
    both = {"and": [{"or": [*distinct[2:], empty]}, either_side]}
    assert asked("(47 distinct linkedTasks or situation) and (status or overview)", {"where": both})["total"] > 0


def _organizations_lists(desk: Desk, counted: list[tuple[str, dict[str, Any], int]]) -> None:
    """The organization's list with every tree the counters answered (`counted`: name, tree and total): the same tasks,
    counted up to the list's bound."""
    for name, tree, total in counted:
        params = {"query": _text(tree), "limit": "10"}
        response = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/tasks", params=params)
        assert response.status_code == 200, (name, response.text)
        body = response.json()
        assert (len(body["tasks"]), body["total"]) == (min(total, 10), min(total, read.ORG_TOTAL_MAX + 1)), name


def _seeded(desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str, tasks: int) -> tuple[Desk, large.Large]:
    """A workgroup of `tasks` tasks for the fixture `name`, and no rate limit for the requests of one test. The seed's
    bulk inserts are the test's own SQL, run as marked fixture setup (`tests/platform/hub/statement_budget.py`):
    reported with the test, not hub work."""
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)
    writer = desk.scene.writer
    events = [desk.scene.wg_event(writer, "task.meta", task=SOURCE, scope_id=desk.wg, wg=desk.wg)]
    created = writer.browser.post("/v1/tasks", json={"task_id": SOURCE, "wg_id": desk.wg, "events": events})
    assert created.status_code == 200, created.text
    with statement_budget.fixture_setup(name):
        return desk, large.seed(desk, SOURCE, tasks)


@pytest.fixture
def seeded(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> tuple[Desk, large.Large]:
    """The large workgroup of `query_cost_scene` (`large.TASKS`), for `test_query_cost_checks.py`."""
    return _seeded(desk, monkeypatch, "seeded", large.TASKS)


@pytest.fixture
def worst(desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> tuple[Desk, large.Large]:
    """The workgroup of this suite (`TASKS`), its tables analyzed, so no plan depends on when autovacuum comes."""
    found = _seeded(desk, monkeypatch, "worst", TASKS)
    with migrated_db.admin() as admin:
        admin.execute("ANALYZE hub.task, hub.task_attention, hub.task_link")
    return found


def test_the_worst_trees_of_the_bounds_answer_the_tasks_they_select(worst: tuple[Desk, large.Large]) -> None:
    """Every worst tree of the module docstring through the routes: each is answered, with the totals of the tasks it
    selects, and the organization's list names the same tasks as the counters."""
    desk, scene = worst
    writer = desk.scene.writer
    # The counters without a query read the counts the hub keeps (ADR-108 section 1b, inventory V67). Until the job
    # `tasks.counts` has counted the workgroup they answer no figure over more than `kept.PRESENT_MAX` tasks, so the
    # job counts it first, as after a deploy; every tree with a query below reads its tasks as before.
    plain = writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts")
    assert scene.tasks + 1 > kept.PRESENT_MAX
    assert (plain.status_code, plain.json()) == (200, {"counting": {"reason": "building"}}), plain.text
    settle_counts(desk)
    counted: list[tuple[str, dict[str, Any], int]] = []

    def asked(name: str, tree: dict[str, Any] | None, *, listed: bool = False, **params: str) -> Any:
        path = f"/v1/workgroups/{desk.wg}/tasks" if listed else f"/v1/orgs/{desk.org}/tasks/counts"
        given = {**params, **({} if tree is None else {"query": _text(tree)})}
        assert len(given.get("query", "")) <= query.MAX_TEXT, name
        response = writer.browser.get(path, params=given)
        assert response.status_code == 200, (name, response.text)
        body = response.json()
        if not listed and tree is not None and not params:
            counted.append((name, tree, body["total"]))
        return body

    by_handle = _leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": scene.hub_number}]})
    by_id = _leaf("task", "in", list={"fn": "linkedTasks", "args": [scene.hub_task]})
    assert asked("no query", None)["total"] == scene.tasks + 1
    # the tasks linked to the task with the most links a task holds, one clause to fifty, by handle and by ID
    for count in (1, 5, 50):
        assert asked(f"linkedTasks by handle x{count}", {"where": {"or": [by_handle] * count}})["total"] == large.LINKS
    assert asked("linkedTasks by ID x50", {"where": {"or": [by_id] * 50}})["total"] == large.LINKS
    unlinked = scene.tasks + 1 - large.LINKS
    assert (
        asked("linkedTasks not in x50", {"where": {"and": [{**by_handle, "op": "not_in"}] * 50}})["total"] == unlinked
    )
    # the fields derived from the attention record, alone and mixed with list functions
    without = asked("situation empty x50", {"where": {"and": [_leaf("situation", "empty")] * 50}})["total"]
    assert 0 < without < scene.tasks
    mixed = [by_handle, _leaf("situation", "empty"), _leaf("overview", "=", value="waiting"), {**by_id, "op": "not_in"}]
    assert asked("linkedTasks and situation x48", {"where": {"or": mixed * 12}})["total"] == scene.tasks + 1
    _lists_beside_derived(asked, scene, by_handle, without)
    # every field with every operator
    trees = _field_trees()
    assert len(trees) > 250
    for name, tree in trees:
        asked(name, tree)
    assert len(counted) > len(trees)
    _organizations_lists(desk, counted)
    # grouped counts and an order by three fields over such trees
    derived = _most(_leaf("situation", "empty"), "or")
    for name, entry in query.registered().items():
        if entry.group:
            assert asked(f"group {name}", derived, group=name)["total"] == without
    for name, tree in (
        ("order", {}),
        ("order and linkedTasks", {"where": {"or": [by_handle] * 50}}),
        ("order and situation", derived),
    ):
        assert len(asked(name, {**tree, "order": ORDER}, listed=True, limit="200")["tasks"]) == 200
    assert len(asked("list and situation", derived, listed=True, limit="200")["tasks"]) == 200


def _plan(desk: Desk, tree: dict[str, Any]) -> str:
    """The plan of the counters' statement for a tree, as the database explains it (nothing is run)."""
    reader = Reader(UUID(desk.scene.writer.id), desk.hub.clock(), readable=lambda: [UUID(desk.wg)])
    (clause,), params = query.condition(query.parse(_text(tree)), reader)
    statement = f"EXPLAIN SELECT t.status, count(*) FROM hub.task t WHERE t.wg_id = ANY(%s) AND {clause} GROUP BY 1"
    return "\n".join(str(row[0]) for row in desk.rows(statement, [UUID(desk.wg)], *params))


def test_no_sub_select_of_a_query_is_run_once_per_task(worst: tuple[Desk, large.Large]) -> None:
    """The plan of a statement with `linkedTasks`. A sub-select the database runs for every task appears in a plan as
    `SubPlan n` under the filter of the task scan; one it runs once is `hashed SubPlan n`, an `InitPlan` or a join. The
    statement of a handle names no task of the row, so every sub-select of it is hashed - in and not in, alone and
    fifty times."""
    desk, scene = worst
    by_handle = _leaf("task", "in", list={"fn": "linkedTasks", "args": [{"number": scene.hub_number}, "blocks"]})
    for tree in (
        {"where": by_handle},
        {"where": {**by_handle, "op": "not_in"}},
        {"where": {"or": [by_handle, {**by_handle, "op": "not_in"}] * 25}},
    ):
        plan = _plan(desk, tree)
        per_task = [
            line for line in plan.splitlines() if re.search(r"(?<!hashed )SubPlan \d+\b", line) and "Filter" in line
        ]
        assert per_task == [], plan
        assert "hashed SubPlan" in plan or "Semi Join" in plan or "InitPlan" in plan, plan
    # the derived source: one sub-select per task for the whole tree, however many clauses read it
    plan = _plan(desk, {"where": {"or": [_leaf("situation", "empty"), _leaf("overview", "=", value="waiting")] * 25}})
    assert len(re.findall(r" on task_attention ", plan)) == 1, plan
