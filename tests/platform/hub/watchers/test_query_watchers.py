"""U-HUB-watchers (ADR-906 sections 6 and 9; work package WM-16a): the list function `watchedBy(user)` of the query
language through the real routes on PostgreSQL - the task list and both counters, `in` and `not in`, a user ID and
`currentUser()`, an agent of a user -, what it tells (nothing a watcher list of a task the caller reads does not
tell; the same empty answer for an unknown user, a user of another organization and a member without watches), every
refusal of its arguments with its pointer, the plan of its statement (its sub-select is run once per request, not per
task), and the switched-off state. Every answer is checked against its contract by the test client."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

import pytest

from agent_hub.orgs import logs
from agent_hub.platform import log as platform_log
from agent_hub.tasks import query
from agent_hub.tasks.query import Reader
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import access, capture, member, tick, unwatch, watch, watchers
from tests.platform.hub.whiteboards.support import Board

FREE = {"extensions": {"contract": False}}
ME = {"fn": "currentUser"}


@pytest.fixture(autouse=True)
def discovered_query() -> Any:
    """The query registry as the app discovers it, before and after each test."""
    query.configure()
    yield
    query.configure()


def _tree(person: Any, op: str = "in") -> dict[str, Any]:
    return {"where": {"field": "task", "op": op, "list": {"fn": "watchedBy", "args": [person]}}}


def _ask(client: Any, path: str, tree: Any, **params: str) -> Any:
    text = tree if isinstance(tree, str) else json.dumps(tree)
    return client.get(path, params={"query": text, **params})


def _listed(board: Board, client: Any, tree: Any) -> set[str]:
    response = _ask(client, f"/v1/workgroups/{board.scene.wg}/tasks", tree, limit="200")
    assert response.status_code == 200, response.text
    return {row["task_id"] for row in response.json()["tasks"]}


def _counted(board: Board, client: Any, tree: Any) -> tuple[int, int]:
    """`total` of the organization's counters and of the caller's counters across organizations."""
    totals = []
    for path in (f"/v1/orgs/{board.scene.org}/tasks/counts", "/v1/me/tasks/counts"):
        response = _ask(client, path, tree)
        assert response.status_code == 200, response.text
        totals.append(response.json()["total"])
    return totals[0], totals[1]


def test_watched_by_lists_and_counts_the_tasks_a_person_watches(board: Board) -> None:
    """`in` and `not in`, by `currentUser()` and by a user ID, in the list and in both counters, alone and beside
    another clause; an ended watch is none, and a watch counts again once it is opened again."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    first, second, third = capture(board, writer), capture(board, writer), capture(board, writer)
    tick(board)
    watch(reader, first)
    unwatch(writer, third)
    every = {first, second, third}
    assert _listed(board, reader.browser, _tree(ME)) == {first}
    assert _listed(board, reader.browser, _tree({"fn": "currentUser", "args": []}, "not_in")) == every - {first}
    assert _listed(board, reader.browser, _tree(writer.id)) == {first, second}
    assert _listed(board, reader.browser, _tree(writer.id, "not_in")) == {third}
    assert _counted(board, reader.browser, _tree(writer.id)) == (2, 2)
    assert _counted(board, reader.browser, _tree(writer.id, "not_in")) == (1, 1)
    assert _counted(board, writer.browser, _tree(ME)) == (2, 2)
    # beside another clause and under `not`
    both = {"where": {"and": [_tree(ME)["where"], _tree(reader.id)["where"]]}}
    assert _listed(board, writer.browser, both) == {first}
    assert _listed(board, writer.browser, {"where": {"not": _tree(reader.id)["where"]}}) == every - {first}
    # an agent of a user asks as that user, and its current user is that user
    agent = agent_client(scene.world.hub, UUID(reader.id))
    assert _listed(board, agent, _tree(ME)) == {first}
    assert _listed(board, agent, _tree(writer.id)) == {first, second}
    # a watch ended is none; watching again counts again
    tick(board)
    unwatch(reader, first)
    assert _listed(board, reader.browser, _tree(ME)) == set()
    tick(board)
    watch(reader, first)
    assert _counted(board, writer.browser, _tree(reader.id)) == (1, 1)


def test_watched_by_tells_nothing_a_watcher_list_does_not(board: Board) -> None:
    """Invariant 2 of ADR-906 section 12: a task the caller cannot read is in no answer, and a person's watch counts
    only while that person reads the task - the rule of the watcher list. An unknown user, a user of another
    organization, a member without access and a member without watches get the same answer, byte for byte."""
    scene = board.scene
    admin, writer, reader = scene.admin, scene.writer, scene.reader
    shown = capture(board, writer)
    tick(board)
    watch(admin, shown)
    hidden_wg = new_id()
    draft = scene.draft
    draft.add("wg_create", admin, wg=hidden_wg, epoch=1)
    assert draft.post(admin, draft.wraps(admin, "wg", hidden_wg, 1, [admin])).status_code == 200
    hidden = new_id()
    meta = scene.wg_event(admin, "task.meta", task=hidden, scope_id=hidden_wg, wg=hidden_wg)
    created = admin.browser.post("/v1/tasks", json={"task_id": hidden, "wg_id": hidden_wg, "events": [meta]})
    assert created.status_code == 200, created.text
    # the admin watches both tasks; the writer reads only the first
    assert _counted(board, admin.browser, _tree(ME)) == (2, 2)
    assert _counted(board, writer.browser, _tree(admin.id)) == (1, 1)
    assert _listed(board, writer.browser, _tree(admin.id)) == {shown}
    # what the writer learns of the admin's watching is what the watcher list of the task the writer reads says
    assert admin.id in {row["user_id"] for row in watchers(writer, shown)["watchers"]}
    # a person who no longer reads the task's workgroup is no watcher of it, here as in the list; access again counts
    access(board, admin, revoked=True)
    assert _listed(board, writer.browser, _tree(admin.id)) == set()
    assert admin.id not in {row["user_id"] for row in watchers(writer, shown)["watchers"]}
    access(board, admin, revoked=False)
    assert _listed(board, writer.browser, _tree(admin.id)) == {shown}
    # nobody's watching differs from anybody else's who watches nothing the caller reads
    elsewhere = Desk(Scene.build(scene.world))
    nobody = [new_id(), scene.stranger.id, elsewhere.scene.writer.id, member(board).id, reader.id]
    for path in (f"/v1/workgroups/{scene.wg}/tasks", f"/v1/orgs/{scene.org}/tasks/counts", "/v1/me/tasks/counts"):
        answers = {(r.status_code, r.content) for r in (_ask(writer.browser, path, _tree(p)) for p in nobody)}
        assert len(answers) == 1, path
        assert next(iter(answers))[0] == 200


def test_a_support_person_learns_what_the_watcher_lists_tell(board: Board) -> None:
    """A support person reads a released workgroup without being a member: no watcher, and over the released tasks
    `watchedBy` answers what the watcher list of each of them answers that person."""
    for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS, platform_log.CACHE):
        cache.clear()
    scene = board.scene
    person = scene.world.user()
    Roots(scene.world.hub).support(person)
    release(Desk(scene), scene.admin, "write", [person])
    first, second = capture(board, scene.writer), capture(board, scene.admin)
    tick(board)
    watch(scene.reader, second)
    for watcher in (scene.writer, scene.reader, scene.admin):
        listed = {
            task for task in (first, second) if watcher.id in {r["user_id"] for r in watchers(person, task)["watchers"]}
        }
        assert _listed(board, person.browser, _tree(watcher.id)) == listed
    assert _listed(board, person.browser, _tree(ME)) == set()


REFUSED = (
    ({"fn": "watchedBy"}, "/query/where/list/args"),
    ({"fn": "watchedBy", "args": []}, "/query/where/list/args"),
    ({"fn": "watchedBy", "args": [new_id(), new_id()]}, "/query/where/list/args"),
    ({"fn": "watchedBy", "args": "x"}, "/query/where/list/args"),
    ({"fn": "watchedBy", "args": [1]}, "/query/where/list/args/0"),
    ({"fn": "watchedBy", "args": ["nope"]}, "/query/where/list/args/0"),
    ({"fn": "watchedBy", "args": [None]}, "/query/where/list/args/0"),
    ({"fn": "watchedBy", "args": [{"number": 1}]}, "/query/where/list/args/0"),
    ({"fn": "watchedBy", "args": [{"fn": "now"}]}, "/query/where/list/args/0/fn"),
    ({"fn": "watchedBy", "args": [{"fn": "nope"}]}, "/query/where/list/args/0/fn"),
    ({"fn": "watchedBy", "args": [{"fn": "watchedBy", "args": []}]}, "/query/where/list/args/0/fn"),
    ({"fn": "watchedBy", "args": [{"fn": "currentUser", "args": [1]}]}, "/query/where/list/args/0/args"),
    ({"fn": "watchedBy", "args": [{"fn": "currentUser", "x": 1}]}, "/query/where/list/args/0"),
    ({"fn": "watchedby", "args": [{"fn": "currentUser"}]}, "/query/where/list/fn"),
)


@pytest.mark.parametrize(("listed", "pointer"), REFUSED, ids=[pointer for _, pointer in REFUSED])
def test_arguments_out_of_form_are_refused_with_their_place(board: Board, listed: Any, pointer: str) -> None:
    writer = board.scene.writer
    tree = {"where": {"field": "task", "op": "in", "list": listed}}
    for path in (f"/v1/workgroups/{board.scene.wg}/tasks", "/v1/me/tasks/counts"):
        response = writer.browser.get(path, params={"query": json.dumps(tree)}, **FREE)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": [pointer]}},
        ), response.text


def test_watched_by_stands_only_after_in_of_task(board: Board) -> None:
    """A list function of tasks: one value is no place of it, and no field but `task` takes it."""
    writer = board.scene.writer
    call = {"fn": "watchedBy", "args": [writer.id]}
    for leaf, pointer in (
        ({"field": "task", "op": "=", "value": call}, "/query/where/value"),
        ({"field": "assignee", "op": "=", "value": call}, "/query/where/value/fn"),
        ({"field": "assignee", "op": "in", "list": call}, "/query/where/list/fn"),
        ({"field": "workgroup", "op": "in", "list": call}, "/query/where/list/fn"),
    ):
        response = writer.browser.get(
            f"/v1/workgroups/{board.scene.wg}/tasks", params={"query": json.dumps({"where": leaf})}, **FREE
        )
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]}), response.text


def test_the_sub_select_is_run_once_per_request(board: Board) -> None:
    """Without a clock, as for `linkedTasks` (`tests/platform/hub/tasks/test_query_cost.py`): the sub-select of
    `watchedBy` names no task of the row, so the plan holds no `SubPlan` the database runs for every task - in and
    not in, alone and fifty times."""
    scene = board.scene
    for _ in range(3):
        capture(board, scene.writer)
    reader = Reader(UUID(scene.writer.id), scene.world.hub.clock(), readable=lambda: [UUID(scene.wg)])
    clause = _tree(scene.writer.id)["where"]
    for tree in (
        {"where": clause},
        {"where": {**clause, "op": "not_in"}},
        {"where": {"or": [clause, {**clause, "op": "not_in"}] * 25}},
    ):
        (condition,), params = query.condition(query.parse(json.dumps(tree)), reader)
        statement = f"EXPLAIN SELECT count(*) FROM hub.task t WHERE t.wg_id = ANY(%s) AND {condition}"
        plan = "\n".join(str(row[0]) for row in board.rows(statement, [UUID(scene.wg)], *params))
        per_task = [
            line for line in plan.splitlines() if re.search(r"(?<!hashed )SubPlan \d+\b", line) and "Filter" in line
        ]
        assert per_task == [], plan
        assert "hashed SubPlan" in plan or "Semi Join" in plan or "InitPlan" in plan, plan


@switched_off
def test_switched_off_a_query_with_watched_by_is_refused_like_an_unknown_parameter(board: Board) -> None:
    """Off, `query` is no parameter of the routes (WM-10): a query that names `watchedBy` is refused byte for byte
    like a name the route never had, and no audit row is written."""
    scene = board.scene
    writer = scene.writer
    capture(board, writer)

    def audited() -> int:
        return int(board.rows("SELECT count(*) FROM hub.audit")[0][0])

    for path in (f"/v1/workgroups/{scene.wg}/tasks", f"/v1/orgs/{scene.org}/tasks/counts", "/v1/me/tasks/counts"):
        before = audited()
        unknown = writer.browser.get(path, params={"nope": json.dumps(_tree(ME))}, **FREE)
        asked = writer.browser.get(path, params={"query": json.dumps(_tree(ME))}, **FREE)
        assert (asked.status_code, asked.content) == (unknown.status_code, unknown.content)
        assert (asked.status_code, asked.json()) == (400, {"error": "request_invalid"})
        assert audited() == before
