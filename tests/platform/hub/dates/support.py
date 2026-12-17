"""Test support of the dates suites (U-HUB-dates): the dates through the fields route, tasks of a level in a topic,
the hub's clock set to a moment, and the rows the hub stored."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import capture, fields, refusal, topic
from tests.platform.hub.workitems.support import second_wg

Json = dict[str, Any]
__all__ = ["capture", "dates", "fields", "new_id", "ok", "refusal", "second_wg", "set_clock", "topic", "typed_task"]


def ok(response: httpx.Response) -> Json:
    assert response.status_code == 200, response.text
    return dict(response.json())


def dates(
    desk: Desk, task: str, actor: Actor | None = None, options: dict[str, Any] | None = None, **values: Any
) -> httpx.Response:
    """`PUT /v1/tasks/{task}/fields` with the dates (`start_date`, `due_date`); `options` of the test client (the
    contract check)."""
    return fields(desk, task, dict(values), actor=actor, **(options or {}))


def typed_task(
    desk: Desk,
    issue_type: str = "task",
    *,
    topic_id: str | None = None,
    parent: str | None = None,
    actor: Actor | None = None,
    wg: str | None = None,
    **values: Any,
) -> str:
    """A captured task of a type, in a topic, under a parent and with field values, each set by `actor` (default: the
    writer), checked."""
    by = actor or desk.scene.writer
    task = capture(desk, actor=by, wg=wg)
    body: Json = {**values}
    if issue_type != "task":
        body["issue_type"] = issue_type
    if parent is not None:
        body["parent_id"] = parent
    if topic_id is not None and parent is None:
        body["topic_id"] = topic_id
    if body:
        ok(fields(desk, task, body, actor=by))
    return task


def set_clock(desk: Desk, moment: str) -> datetime:
    """The hub's clock stands at `moment` (an instant of the API's form) from now on."""
    found = datetime.fromisoformat(moment)
    desk.hub.clock._now = found
    return found


def row_of(desk: Desk, task: str, actor: Actor | None = None, **params: str) -> Json:
    """`GET /v1/tasks/{task}` as `actor` (default: the reader), checked."""
    return ok((actor or desk.scene.reader).browser.get(f"/v1/tasks/{task}", params=params or None))


def epic_in(desk: Desk, topic_id: str, actor: Actor | None = None, wg: str | None = None, **values: Any) -> str:
    return typed_task(desk, "epic", topic_id=topic_id, actor=actor, wg=wg, **values)


def link(desk: Desk, source: str, target: str, kind: str = "blocks", actor: Actor | None = None) -> str:
    """A link `source` -> `target` of a kind (ADR-455 section 4), checked; its ID."""
    found = new_id()
    body = {"link_id": found, "to_task_id": target, "kind": kind}
    ok((actor or desk.scene.writer).browser.post(f"/v1/tasks/{source}/links", json=body))
    return found
