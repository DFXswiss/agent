"""U-HUB-boards (ADR-906 sections 3 and 11, invariants 10 and 11; work package WM-05): while the switch is off every
route of the area is answered like a path the hub never had, the field `rank` like a key the fields route never had
(pointing at the field), `order=rank` like an order the list never had, the kind `board.profile` like a kind the hub
does not have; the task row carries no rank. The integrity stays on: a new task is ranked all the same."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.boards.support import capture, fields, rank_of, refusal
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}


@switched_off
def test_switched_off_the_routes_the_field_the_order_and_the_kind_are_unknown(desk: Desk) -> None:
    org, admin, task = desk.org, desk.scene.admin.browser, capture(desk)
    values = {"org": org, "board": new_id(), "topic": new_id(), "column": "todo"}
    routes = (
        ("GET", "/v1/orgs/{org}/topics/{topic}/boards"),
        ("GET", "/v1/orgs/{org}/boards/{board}"),
        ("PUT", "/v1/orgs/{org}/boards/{board}"),
        ("POST", "/v1/orgs/{org}/boards/{board}/archive"),
        ("POST", "/v1/orgs/{org}/boards/{board}/unarchive"),
        ("GET", "/v1/orgs/{org}/boards/{board}/view"),
        ("GET", "/v1/orgs/{org}/boards/{board}/columns/{column}/cards"),
        ("GET", "/v1/orgs/{org}/boards/{board}/lanes"),
    )
    for method, template in routes:
        path = template.format(**values)
        empty: dict[str, Any] = {}
        for body in (None, empty):
            found = admin.request(method, path, json=body, **OFF_CONTRACT)
            never = admin.request(method, path.replace("/v1/", "/v1/nope-", 1), json=body, **OFF_CONTRACT)
            assert (found.status_code, found.content) == (never.status_code, never.content), (method, path)
            assert found.status_code == 404
    # the route of many is answered like any other path under /v1/tasks/ that the hub does not have
    body = {"task_ids": [task], "before_task_id": task}
    found = admin.post("/v1/tasks/rank", json=body, **OFF_CONTRACT)
    never = admin.post(f"/v1/tasks/{new_id()}x", json=body, **OFF_CONTRACT)
    assert (found.status_code, found.content) == (never.status_code, never.content)
    answer = fields(desk, task, {"rank": {"before_task_id": task}}, **OFF_CONTRACT)
    assert answer.json() == {"error": "request_invalid", "detail": {"pointers": ["/rank"]}}
    listed = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"order": "rank"}, **OFF_CONTRACT)
    assert refusal(listed) == (400, "request_invalid", {"pointers": ["/order"]})
    scene = desk.scene
    found = scene.post(scene.admin, scene.org_event(scene.admin, "board.profile", ref=new_id()), **OFF_CONTRACT)
    never = scene.post(scene.admin, scene.org_event(scene.admin, "nope.kind", ref=new_id()), **OFF_CONTRACT)
    assert (found.status_code, found.content) == (never.status_code, never.content)
    read = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds=board.profile", **OFF_CONTRACT)
    unknown = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds=nope.kind", **OFF_CONTRACT)
    assert (read.status_code, read.content) == (unknown.status_code, unknown.content)
    # the row carries no rank, but the task has one: the trigger ranks every insert whatever the switch says
    row = desk.scene.reader.browser.get(f"/v1/tasks/{task}").json()["task"]
    assert "rank" not in row
    later = capture(desk)
    assert rank_of(desk, task) < rank_of(desk, later)


def test_switched_on_the_kind_is_written_by_an_admin(desk: Desk) -> None:
    scene = desk.scene
    taken = scene.post(scene.admin, scene.org_event(scene.admin, "board.profile", ref=new_id()))
    assert taken.status_code == 200, taken.text
    refused = scene.post(scene.writer, scene.org_event(scene.writer, "board.profile", ref=new_id()))
    assert refused.json() == {"error": "author_not_writer"}
