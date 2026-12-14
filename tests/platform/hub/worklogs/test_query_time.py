"""U-HUB-worklogs (ADR-906 sections 6 and 9; work package WM-16b): the query fields `original_estimate`,
`remaining_estimate` and `time_spent` through the real task list on PostgreSQL - every comparison, `empty`, the
order by an estimate in both directions with the tasks without one last, the time spent over live logs only - and the
switched-off state. Every answer is checked against its contract by the test client."""

from __future__ import annotations

import json
from typing import Any

from tests.platform.hub.conftest import switched_off
from tests.platform.hub.watchers.support import execute
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.worklogs.support import capture, log, void

FREE = {"extensions": {"contract": False}}


def _listed(board: Board, tree: dict[str, Any], **free: Any) -> Any:
    return board.scene.writer.browser.get(
        f"/v1/workgroups/{board.scene.wg}/tasks", params={"query": json.dumps(tree), "limit": "200"}, **free
    )


def _ids(board: Board, tree: dict[str, Any]) -> list[str]:
    response = _listed(board, tree)
    assert response.status_code == 200, response.text
    return [row["task_id"] for row in response.json()["tasks"]]


def _where(field: str, op: str, value: Any = None) -> dict[str, Any]:
    leaf: dict[str, Any] = {"field": field, "op": op}
    if value is not None:
        leaf["value"] = value
    return {"where": leaf}


def test_the_time_fields_select_and_order(board: Board) -> None:
    scene = board.scene
    small, large, none = capture(board, scene.writer), capture(board, scene.writer), capture(board, scene.writer)
    execute(board, "UPDATE hub.task SET estimate_seconds = 3600, remaining_seconds = 600 WHERE id = %s", small)
    execute(board, "UPDATE hub.task SET estimate_seconds = 36000, remaining_seconds = 0 WHERE id = %s", large)
    log(board, scene.writer, small, 1800, adjust="leave")
    voided = log(board, scene.writer, large, 7200, adjust="leave")["worklog"]["worklog_id"]
    void(board, scene.writer, large, voided)
    log(board, scene.writer, large, 60, adjust="leave")
    assert set(_ids(board, _where("original_estimate", ">", 3600))) == {large}
    assert set(_ids(board, _where("original_estimate", "<=", 3600))) == {small}
    assert set(_ids(board, _where("original_estimate", "empty"))) == {none}
    assert set(_ids(board, _where("remaining_estimate", "=", 0))) == {large}
    assert set(_ids(board, _where("remaining_estimate", "!=", 0))) == {small}
    # the voided log counts nowhere: the large task has spent one minute
    assert set(_ids(board, _where("time_spent", ">=", 1800))) == {small}
    assert set(_ids(board, _where("time_spent", "=", 0))) == {none}
    assert set(_ids(board, _where("time_spent", "empty"))) == set()
    ordered = {"order": [{"field": "original_estimate", "dir": "desc"}]}
    assert _ids(board, ordered) == [large, small, none]
    ordered = {"order": [{"field": "remaining_estimate", "dir": "asc"}]}
    assert _ids(board, ordered) == [large, small, none]
    # the rows carry what a client evaluates: `time.original`, `time.remaining`, `time.spent`
    rows = {row["task_id"]: row["time"] for row in _listed(board, {}).json()["tasks"]}
    assert rows[large] == {"original": 36000, "remaining": 0, "spent": 60}


def test_time_spent_orders_nothing_and_values_are_numbers(board: Board) -> None:
    scene = board.scene
    capture(board, scene.writer)
    for tree, pointer in (
        ({"order": [{"field": "time_spent", "dir": "asc"}]}, "/query/order/0/field"),
        (_where("original_estimate", "=", "2h"), "/query/where/value"),
        (_where("original_estimate", "=", 2**53), "/query/where/value"),
        (_where("time_spent", "=", 1.5), "/query/where/value"),
    ):
        answer = _listed(board, tree, **FREE)
        assert answer.status_code == 400, (tree, answer.text)
        assert answer.json()["detail"]["pointers"] == [pointer]


@switched_off
def test_switched_off_the_query_parameter_is_no_parameter(board: Board) -> None:
    scene = board.scene
    capture(board, scene.writer)
    answer = _listed(board, _where("time_spent", ">", 0), **FREE)
    assert answer.status_code == 400
