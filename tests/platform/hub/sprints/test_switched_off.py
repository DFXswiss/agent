"""U-HUB-sprints (ADR-906 sections 4 and 11, invariants 10 and 11; work package WM-07): while the switch is off every
route of the area and the parameter `sprint` of the board routes - which are off themselves - are answered like a path
the hub never had, the fields `sprint_id` and `points` like a switched-off field (pointing at the field), the query
fields like fields the hub does not have, the kind `sprint.profile` like a kind the hub does not have; the task row
carries neither field. The integrity stays on: a move to another topic still takes a task out of its sprint."""

from __future__ import annotations

import json
from typing import Any

from tests.platform.hub.conftest import switched_off
from tests.platform.hub.sprints.support import capture, fields, refusal
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

OFF: dict[str, Any] = {"extensions": {"contract": False}}


@switched_off
def test_switched_off_the_routes_the_fields_and_the_kind_are_unknown(desk: Desk) -> None:
    org, admin, task = desk.org, desk.scene.admin.browser, capture(desk)
    values = {"org": org, "board": new_id(), "sprint": new_id()}
    routes = (
        ("GET", "/v1/orgs/{org}/boards/{board}/sprints"),
        ("GET", "/v1/orgs/{org}/sprints/{sprint}"),
        ("PUT", "/v1/orgs/{org}/sprints/{sprint}"),
        ("POST", "/v1/orgs/{org}/sprints/{sprint}/start"),
        ("POST", "/v1/orgs/{org}/sprints/{sprint}/complete"),
        ("POST", "/v1/orgs/{org}/sprints/{sprint}/archive"),
        ("POST", "/v1/orgs/{org}/sprints/{sprint}/unarchive"),
        ("GET", "/v1/orgs/{org}/sprints/{sprint}/health"),
        ("GET", "/v1/orgs/{org}/boards/{board}/backlog"),
        ("GET", "/v1/orgs/{org}/boards/{board}/backlog/tasks"),
    )
    for method, template in routes:
        path = template.format(**values)
        empty: dict[str, Any] = {}
        for body in (None, empty):
            found = admin.request(method, path, json=body, **OFF)
            never = admin.request(method, path.replace("/v1/", "/v1/nope-", 1), json=body, **OFF)
            assert (found.status_code, found.content) == (never.status_code, never.content), (method, path)
            assert found.status_code == 404
    for name, value in (("sprint_id", new_id()), ("points", 3)):
        assert refusal(fields(desk, task, {name: value}, **OFF)) == (400, "request_invalid", {"pointers": [f"/{name}"]})
    query = {"where": {"field": "points", "op": "empty"}}
    listed = desk.scene.reader.browser.get(
        f"/v1/workgroups/{desk.wg}/tasks", params={"query": json.dumps(query)}, **OFF
    )
    assert listed.status_code == 400
    scene = desk.scene
    found = scene.post(scene.writer, scene.org_event(scene.writer, "sprint.profile", ref=new_id()), **OFF)
    never = scene.post(scene.writer, scene.org_event(scene.writer, "nope.kind", ref=new_id()), **OFF)
    assert (found.status_code, found.content) == (never.status_code, never.content)
    row = scene.reader.browser.get(f"/v1/tasks/{task}").json()["task"]
    assert "sprint_id" not in row and "points" not in row


def test_switched_on_the_kind_is_written_by_a_member(desk: Desk) -> None:
    scene = desk.scene
    taken = scene.post(scene.writer, scene.org_event(scene.writer, "sprint.profile", ref=new_id()))
    assert taken.status_code == 200, taken.text
