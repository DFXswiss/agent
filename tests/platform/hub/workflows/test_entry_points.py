"""U-HUB-workflows (ADR-906 sections 1, 11 and 12; work package WM-02): every way into the workflows area with input
of any shape, with the feature switched off, and for callers without the right.

- **Input of any shape** - a seeded fuzz of every JSON body and every path and query parameter of the 13 routes and
  of the two fields of `PUT /v1/tasks/{task}/fields`: each is answered with the hub's own refusal or taken, never
  with a failure of the hub (5xx).
- **Switched off**, a route of the area is answered byte for byte like a path the hub never had, with no audit row;
  the two event kinds, written and read, like a kind the hub does not have; `status_id` and `resolution_id` of the
  fields route with the refusal of a key the route does not take, pointing at the field (ADR-906 section 11: a
  switched-off field is told apart from an unknown name), and no audit row.
- **Rights**: the admin of another organization, a person of it, an agent of a member and a support person with a
  released workgroup get the same answer for what exists as for what does not (the reader of a task without its
  workgroup: `test_the_moves_of_a_task_are_read_by_its_readers_only`).
"""

from __future__ import annotations

import json
from random import Random
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import pytest

from agent_hub.events.routes import KINDS
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, resolution, status, topic

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
ROUTES = (
    ("GET", "/v1/orgs/{org}/workflows"),
    ("GET", "/v1/orgs/{org}/workflows/{workflow}"),
    ("PUT", "/v1/orgs/{org}/workflows/{workflow}"),
    ("POST", "/v1/orgs/{org}/workflows/{workflow}/archive"),
    ("POST", "/v1/orgs/{org}/workflows/{workflow}/unarchive"),
    ("GET", "/v1/orgs/{org}/resolutions"),
    ("PUT", "/v1/orgs/{org}/resolutions/{resolution}"),
    ("POST", "/v1/orgs/{org}/resolutions/{resolution}/archive"),
    ("POST", "/v1/orgs/{org}/resolutions/{resolution}/unarchive"),
    ("GET", "/v1/orgs/{org}/topics/work"),
    ("GET", "/v1/orgs/{org}/topics/{topic}/work"),
    ("PUT", "/v1/orgs/{org}/topics/{topic}/workflow"),
    ("GET", "/v1/tasks/{task}/transitions"),
)
"""The 13 routes of the area (`agent_hub.workflows.routes`)."""
QUERIES = {
    "/v1/orgs/{org}/workflows": ("archived",),
    "/v1/orgs/{org}/resolutions": ("archived", "after", "limit"),
    "/v1/orgs/{org}/topics/work": ("workflow", "before", "limit", "all"),
}
TEXTS = (
    "",
    "x",
    "0",
    "-1",
    "true",
    "null",
    "1e9",
    "\u00e4",
    "\u2028",
    "a" * 300,
    "01930000-0000-7000-8000-0000000000zz",
)
SCALARS: tuple[tuple[Any, ...], ...] = (
    (None,),
    (True, False),
    (0, -1, 1, 2**31, 2**53, -(2**63), 9999, 10000),
    (0.5, -0.0, 1e308),
    TEXTS,
)
KEYS = ("statuses", "transitions", "expected_version", "status_id", "category", "position", "workflow_id", "x")


def _shape(random: Random, depth: int = 0) -> Any:
    """A JSON value of any shape: scalars of every type at their edges, IDs, and nested lists and objects."""
    choice = random.randrange(len(SCALARS) + (3 if depth < 3 else 1))
    if choice < len(SCALARS):
        return random.choice(SCALARS[choice])
    if choice == len(SCALARS):
        return new_id()
    items = range(random.randrange(4))
    if choice == len(SCALARS) + 1:
        return [_shape(random, depth + 1) for _item in items]
    return {random.choice(KEYS): _shape(random, depth + 1) for _item in items}


def _mutated(random: Random, value: Any) -> Any:
    """`value` with one place replaced by a value of any shape, a key removed or a key added."""
    if isinstance(value, dict) and value:
        key = random.choice(sorted(value))
        found = dict(value)
        action = random.randrange(3)
        if action == 0:
            del found[key]
        elif action == 1:
            found[key] = _mutated(random, found[key]) if random.random() < 0.5 else _shape(random)
        else:
            found[random.choice(("extra", "name", "id", key + "_"))] = _shape(random)
        return found
    if isinstance(value, list) and value:
        found_list = list(value)
        index = random.randrange(len(found_list))
        found_list[index] = _mutated(random, found_list[index]) if random.random() < 0.5 else _shape(random)
        if random.random() < 0.2:
            found_list.append(_shape(random))
        return found_list
    return _shape(random)


def _taken_or_refused(response: httpx.Response, what: object) -> int:
    """The hub took the request or refused it with its own refusal - never a failure of its own."""
    assert response.status_code < 500, (what, response.status_code, response.text)
    if response.status_code != 200:
        assert isinstance(response.json().get("error"), str), (what, response.text)
    return response.status_code


def _scene(desk: Desk) -> dict[str, str]:
    """A workflow with an own status, a resolution, a topic that uses the workflow and a task in that topic."""
    flow = Flow(desk, statuses=[status(new_id(), "inProgress")])
    flow.transitions = [{"transition_id": new_id(), "to_status_id": flow.statuses[3]["status_id"], "conditions": []}]
    flow.saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    task = capture(desk)
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    return {
        "org": desk.org,
        "workflow": flow.id,
        "resolution": resolution(desk),
        "topic": subject,
        "task": task,
        "status": str(flow.statuses[3]["status_id"]),
    }


def _path(template: str, values: dict[str, str]) -> str:
    return template.format(**values)


def test_input_of_any_shape_is_taken_or_refused_never_a_failure(desk: Desk) -> None:
    """A seeded fuzz of every way into the area. Each body route gets mutations of a valid body and values of any
    shape; each path parameter and each query parameter texts of any form; the fields route `status_id` and
    `resolution_id` of any shape, alone and beside the fields they come with."""
    random = Random(90602)
    values = _scene(desk)
    admin = desk.scene.admin.browser
    valid: dict[str, Any] = {
        "PUT /v1/orgs/{org}/workflows/{workflow}": Flow(desk).body(),
        "PUT /v1/orgs/{org}/resolutions/{resolution}": {"position": 1},
        "PUT /v1/orgs/{org}/topics/{topic}/workflow": {"workflow_id": values["workflow"], "mapping": {}},
    }
    seen: set[int] = set()
    for method, template in ROUTES:
        key = f"{method} {template}"
        for _round in range(60 if method != "GET" else 15):
            if method == "GET":
                body: Any = None
            elif key in valid and random.random() < 0.7:
                body = _mutated(random, valid[key])
            else:
                body = _shape(random) if random.random() < 0.6 else {}
            path = _path(template, values)
            if random.random() < 0.3:
                # one path parameter of any form
                name = random.choice([part[1:-1] for part in template.split("/") if part.startswith("{")])
                path = _path(template, {**values, name: quote(random.choice(TEXTS) or "-", safe="")})
            query = {name: random.choice(TEXTS) for name in QUERIES.get(template, ()) if random.random() < 0.6}
            response = admin.request(method, path, params=query, json=body, **OFF_CONTRACT)
            seen.add(_taken_or_refused(response, (key, path, query, body)))
        # a body that is no JSON object at all
        if method != "GET":
            raw = admin.request(
                method,
                _path(template, values),
                content=b"\xff{" if random.random() < 0.5 else b"[]",
                headers={"content-type": "application/json"},
                **OFF_CONTRACT,
            )
            seen.add(_taken_or_refused(raw, (key, "raw")))
    # the two fields of the fields route, alone and beside the fields they come with
    for _round in range(150):
        body = {random.choice(("status_id", "resolution_id")): _shape(random)}
        if random.random() < 0.5:
            body[random.choice(("status", "topic_id", "status_id", "resolution_id"))] = random.choice(
                ("todo", "inProgress", "completed", values["status"], values["topic"], None, _shape(random))
            )
        seen.add(_taken_or_refused(fields(desk, values["task"], body, **OFF_CONTRACT), body))
    assert {200, 400} <= seen, seen


# ------------------------------------------------------------------------------------------------------ switched off


def _answer(response: httpx.Response) -> tuple[int, bytes, str | None]:
    return response.status_code, response.content, response.headers.get("content-type")


def _audit_rows(desk: Desk) -> int:
    """The audit rows but the hub's record of refused requests (`request.refused`), which a refused request with a
    key the route never had gets in the same way."""
    return int(desk.rows("SELECT count(*) FROM hub.audit WHERE action <> 'request.refused'")[0][0])


@switched_off
def test_switched_off_every_request_is_answered_as_before(desk: Desk) -> None:
    """Off (ADR-906 section 11): each of the 13 routes, with and without a body, as a path the hub never had - the
    same status, the same body bytes and no audit row; `status_id` and `resolution_id` of the fields route as a key
    the route never had, alone and beside a known field; the two event kinds as a kind the hub does not have, for a
    write and for a read."""
    org, admin, task = desk.org, desk.scene.admin.browser, capture(desk)
    values = {"org": org, "workflow": new_id(), "resolution": new_id(), "topic": new_id(), "task": task}
    before = _audit_rows(desk)
    for method, template in ROUTES:
        path = _path(template, values)
        unknown = path.replace("/v1/", "/v1/nope-", 1)
        for body in (None, {}, {"position": 0}):
            for query in ({}, {"archived": "true"}):
                found = admin.request(method, path, params=query, json=body, **OFF_CONTRACT)
                never = admin.request(method, unknown, params=query, json=body, **OFF_CONTRACT)
                assert _answer(found) == _answer(never), (method, path, body, query)
                assert found.status_code == 404
    assert _audit_rows(desk) == before
    for key in ("status_id", "resolution_id"):
        sent: list[dict[str, Any]] = [{key: None}, {key: new_id()}, {key: "x"}, {key: None, "status": "completed"}]
        for body in sent:
            found = fields(desk, task, body, **OFF_CONTRACT)
            renamed = {("nope_id" if name == key else name): value for name, value in body.items()}
            never = fields(desk, task, renamed, **OFF_CONTRACT)
            # the same refusal; a field of a switched-off feature is told apart from a name the route never had by
            # its pointer alone (ADR-906 section 11, `agent_hub.tasks.fields.requested`: an unknown name is request
            # text and is never repeated, so it points at the body)
            assert (found.status_code, never.status_code) == (400, 400)
            assert found.json() == {"error": "request_invalid", "detail": {"pointers": [f"/{key}"]}}, body
            assert never.json() == {"error": "request_invalid", "detail": {"pointers": [""]}}, body
    assert _audit_rows(desk) == before
    scene = desk.scene
    for kind in ("workflow.profile", "resolution.profile"):
        for author in (scene.admin, scene.writer, scene.stranger):
            found = scene.post(author, scene.org_event(author, kind, ref=new_id()), **OFF_CONTRACT)
            never = scene.post(author, scene.org_event(author, "nope.kind", ref=new_id()), **OFF_CONTRACT)
            assert _answer(found) == _answer(never), (kind, author.id)
        for named in ("{}", "{},org.profile", "org.profile,{}"):
            found = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds={named.format(kind)}", **OFF_CONTRACT)
            unknown_kind = named.format("nope.kind")
            never = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds={unknown_kind}", **OFF_CONTRACT)
            assert _answer(found) == _answer(never), (kind, named)
    assert (
        desk.rows("SELECT count(*) FROM hub.event WHERE kind IN ('workflow.profile', 'resolution.profile')")[0][0] == 0
    )


def test_one_read_names_every_kind_of_the_matrix(desk: Desk) -> None:
    """The web client's pull after `resync` names every kind but the bulk ones in one read (`OTHER_KINDS`); with
    the two kinds of this package that list outgrew the 32 kinds a read took, so a read takes 64 - every kind of the
    matrix, in one read, the longest list there is."""
    named = ",".join(sorted(KINDS))
    assert len(KINDS) <= 64
    response = desk.scene.reader.browser.get(f"/v1/scopes/{desk.org}/events", params={"kinds": named})
    assert response.status_code == 200, response.text
    more = ",".join([*sorted(KINDS), *(f"x.k{index}" for index in range(65 - len(KINDS)))])
    refused = desk.scene.reader.browser.get(f"/v1/scopes/{desk.org}/events", params={"kinds": more}, **OFF_CONTRACT)
    assert (refused.status_code, refused.json()) == (400, {"error": "request_invalid"})


# ------------------------------------------------------------------------------------------------------------ rights


@pytest.fixture
def roots(desk: Desk) -> Roots:
    """The platform log of the test hub, in which a support person gets its role (ADR-096)."""
    return Roots(desk.hub)


def test_no_caller_without_the_right_learns_what_exists(desk: Desk, roots: Roots) -> None:
    """The admin of another organization, the founder of a third one and a support person with the workgroup
    released: each route answers the same for the objects that exist as for IDs that name nothing, and changes
    nothing. An agent of a member reads what its user reads and is refused every configuration like its user."""
    values = _scene(desk)
    nothing = {**values, **{name: new_id() for name in ("workflow", "resolution", "topic", "task")}}
    world = desk.scene.world
    supporter = world.user()
    roots.support(supporter)
    assert release(desk, desk.scene.admin, "read", [supporter]).status_code == 200
    elsewhere = desk.scene.world.public_org().founder
    callers: dict[str, Any] = {
        "another organization": desk.scene.stranger.browser,
        "its own organization": elsewhere.browser,
        "an agent": agent_client(desk.hub, UUID(desk.scene.writer.id)),
        "support": supporter.browser,
    }
    bodies: dict[str, Any] = {"PUT": {"position": 0}, "POST": {}, "GET": None}
    version = Flow(desk, id=values["workflow"]).read()["version"]
    for who, client in callers.items():
        for method, template in ROUTES:
            if template.startswith("/v1/tasks/") and who == "support":
                continue  # a support person reads the tasks of a released workgroup (ADR-096): asked below
            body = bodies[method]
            if template.endswith("/workflows/{workflow}") and method == "PUT":
                body = Flow(desk, id=values["workflow"]).body()
            if template.endswith("/workflow") and method == "PUT":
                body = {"workflow_id": None}
            found = client.request(method, _path(template, values), json=body, **OFF_CONTRACT)
            none = client.request(method, _path(template, nothing), json=body, **OFF_CONTRACT)
            if who == "an agent" and method == "GET":
                # an agent is authorised as its user, a member who reads (11-agent-access.md): it reads what its
                # user reads, and nothing of what does not exist
                as_user = desk.scene.writer.browser.get(_path(template, values), **OFF_CONTRACT)
                assert _answer(found) == _answer(as_user), (who, template)
                assert none.status_code in (200, 404), (who, template, none.text)
                continue
            assert found.status_code in (401, 403, 404), (who, method, template, found.text)
            assert _answer(found) == _answer(none), (who, method, template)
    # a support person reads the moves of a task of the released workgroup, as it reads the task (ADR-096)
    read = supporter.browser.get(f"/v1/tasks/{values['task']}/transitions")
    assert (read.status_code, read.json()["workflow_id"]) == (200, values["workflow"]), read.text
    # nothing changed
    assert Flow(desk, id=values["workflow"]).read()["version"] == version
    assert desk.rows("SELECT count(*) FROM hub.resolution WHERE archived_at IS NOT NULL")[0][0] == 0
    stored = desk.rows("SELECT workflow_id FROM hub.topic_workflow WHERE topic_id = %s", values["topic"])
    assert json.dumps([str(row[0]) for row in stored]) == json.dumps([values["workflow"]])
