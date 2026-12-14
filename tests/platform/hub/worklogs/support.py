"""Test support of the time suites (U-HUB-worklogs): work logs and estimates through the browser API, each answer
checked against its contract by the test client, and the rows and audit rows as the hub stored them."""

from __future__ import annotations

from typing import Any

import httpx

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.watchers.support import audits, capture, tick
from tests.platform.hub.whiteboards.support import Board

Json = dict[str, Any]
START = "2026-12-14T08:00:00.000Z"

__all__ = ["START", "audits", "capture", "estimates", "log", "logged", "new_id", "spent", "tick", "void"]


def logged(actor: Actor, task: str, seconds: int = 3600, **body: Any) -> httpx.Response:
    """`POST /v1/tasks/{task}/worklogs` with a new log ID unless `body` names one."""
    payload = {"worklog_id": new_id(), "started_at": START, "seconds": seconds, **body}
    return actor.browser.post(f"/v1/tasks/{task}/worklogs", json=payload)


def log(board: Board, actor: Actor, task: str, seconds: int = 3600, **body: Any) -> Json:
    """A log that is stored, at a time of its own: the answer."""
    tick(board)
    response = logged(actor, task, seconds, **body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def void(board: Board, actor: Actor, task: str, worklog: str, **body: Any) -> Json:
    """A void that is stored, at a time of its own: the answer."""
    tick(board)
    response = actor.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json=body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def estimates(board: Board, task: str) -> tuple[int | None, int | None]:
    row = board.rows("SELECT estimate_seconds, remaining_seconds FROM hub.task WHERE id = %s", task)[0]
    return row[0], row[1]


def spent(board: Board, task: str) -> int:
    """The time spent as the database sums it, independently of the hub's code."""
    found = board.rows(
        "SELECT COALESCE(sum(seconds), 0) FROM hub.work_log WHERE task_id = %s AND voided_at IS NULL", task
    )
    return int(found[0][0])
