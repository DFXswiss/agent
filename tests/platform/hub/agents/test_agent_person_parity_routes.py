"""The guard of the person's agent with full access, over every writing route (`docs/platform/spec/11-agent-access.md`
section 6): what a person may do, the person's connected agent may do too, with the same outcome.

Two checks, both through the real routes of two fresh hubs that differ in nothing but the caller:

- the generic comparison sends the same request to every route of `route_parity_table.py` as the person and as the agent
  - the IDs of the scene in the path, a valid body of the route's contract - and requires the same answer. Where a
  written decision keeps the agent out, it requires exactly the refusal of the table and that the person passes;
- the parity cases (`route_parity_cases.py`) play what depends on who signed or wrote something and compare every answer
  and every row the hub keeps afterwards.

That every route has its entry is checked in the light checks (`tests/platform/test_agent_route_parity_table.py`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import cache
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.agents import route_parity_cases as cases
from tests.platform.hub.agents import route_parity_table as table
from tests.platform.hub.agents.route_parity_stage import Role, Stage, Unequal, compare_state, plain, staged
from tests.platform.hub.conftest import contracts_registry, endpoints
from tests.platform.hub.milestones.support import tag

NO_CONTRACT = {"contract": False}
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PARAM = re.compile(r"\{([^}:]+)[^}]*\}")
LAST = ("POST /v1/session/end", "DELETE /v1/me/registration")
"""The routes that end the caller's own access: compared after every other one."""
FIXED = {
    "epoch": "1",
    "index": "0",
    "kind": "github",
    "mode": "goal",
    "name": "agent",
    "number": "7",
    "operation": "read",
    "owner": "dfxswiss",
    "scope": "org",
    "slot": "device",
    "tag": tag(1),
    "vm": "vm-00000001",
}
"""Path parameters that are no ID."""

Json = dict[str, Any]


@cache
def _bodies() -> Mapping[str, Any]:
    """`{route without parameter names: a valid request body of its contract}`."""
    found = {}
    registry = contracts_registry()
    for endpoint in endpoints():
        row = endpoint.row
        if row["method"] not in table.WRITING or row["request"] is None or row["request_kind"] != "body":
            continue
        valid = registry.fixtures(row["request"])["valid"]
        chosen = next((path for path in valid if path.stem == "basic"), valid[0] if valid else None)
        if chosen is not None:
            body = json.loads(chosen.read_text(encoding="utf-8"))
            found[PARAM.sub("{}", f"{row['method']} {row['path']}")] = body
    return found


def _known(stage: Stage) -> Json:
    """The IDs of the scene by the names the paths and bodies use for them."""
    task, session = stage.scene.start_session()
    ids = {
        "org": stage.scene.org,
        "wg": stage.scene.wg,
        "task": task,
        "session": session,
        "device": stage.scene.device.id,
        "user": stage.person.id,
        "person": stage.person.id,
    }
    return {**ids, **{f"{name}_id": ident for name, ident in ids.items()}}


def _placed(body: Any, known: Json) -> Any:
    """`body` with the IDs of the scene where it names an organization, a workgroup, a task and so on."""
    if isinstance(body, dict):
        return {
            key: known[key]
            if key in known and isinstance(value, str) and UUID.fullmatch(value)
            else _placed(value, known)
            for key, value in body.items()
        }
    return [_placed(item, known) for item in body] if isinstance(body, list) else body


def _order(route: str) -> tuple[int, int, str]:
    """What creates comes before what changes and what removes, so the later requests find something."""
    method, path = route.split(" ", 1)
    return ("PUT", "POST", "PATCH", "DELETE").index(method), path.count("{"), path


def _sent(stage: Stage, routes: list[str]) -> dict[str, tuple[int, Any]]:
    """`{route: (status, plain answer)}` of one request per route by the stage's actor. The clock moves on between two
    requests, so the limit of requests per minute is met by neither side."""
    known, bodies = _known(stage), _bodies()
    made: dict[str, str] = {}
    answers = {}

    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "scope_id":
            return str(stage.scene.org)
        return str(known.get(name) or FIXED.get(name) or made.setdefault(name, uuid7()))

    for route in routes:
        method, path = route.split(" ", 1)
        options: Json = {"extensions": NO_CONTRACT}
        if method != "DELETE":
            options["json"] = _placed(bodies.get(PARAM.sub("{}", route), {}), known)
        response = stage.actor.browser.request(method, PARAM.sub(value, path), **options)
        body = response.json() if response.content else None
        answers[route] = (response.status_code, plain(body, {**stage.names, **{i: f"<{n}>" for n, i in made.items()}}))
        stage.hub.clock.advance(1)
    return answers


def _code(answer: tuple[int, Any]) -> tuple[int, Any]:
    return answer[0], answer[1].get("error") if isinstance(answer[1], dict) else None


@pytest.mark.parametrize("by", ["admin", "writer"])
def test_the_agent_gets_the_answer_of_its_person_on_every_writing_route(by: Role) -> None:
    """The organization's admin and the writer of a workgroup, each against the own agent."""
    routes = [
        *sorted(table.ENTRIES - table.EXCEPTED - set(LAST), key=_order),
        *sorted(table.EXCEPTED, key=_order),
        *LAST,
    ]
    sides = []
    for as_agent in (False, True):
        with staged(by, as_agent=as_agent) as stage:
            sides.append(_sent(stage, routes))
    person, agent = sides
    # a refusal of the handler comes after the check of the right, which only the admin has
    refusals = {**table.EXCEPTIONS, **(table.HANDLER if by == "admin" else {})}

    def equal(route: str) -> bool:
        if route in table.OWN_SIGN_IN:
            return _code(person[route]) == _code(agent[route])
        return person[route] == agent[route]

    different = {
        route: {"person": person[route], "agent": agent[route]}
        for route in routes
        if route not in refusals and route not in table.AGENT_ONLY and not equal(route)
    }
    assert different == {}, "the agent of a person gets another answer than the person: " + json.dumps(
        different, indent=1, default=str
    )
    # a written decision keeps the agent out: exactly this refusal, and the person is not refused
    expected = {route: (refusal.status, refusal.code) for route, refusal in refusals.items()}
    assert {route: _code(agent[route]) for route in expected} == expected
    assert [route for route in expected if _code(person[route]) == expected[route]] == []
    bridge = {route: (refusal.status, refusal.code) for route, refusal in table.AGENT_ONLY.items()}
    assert {route: _code(person[route]) for route in bridge} == bridge
    assert [route for route in bridge if _code(agent[route]) == bridge[route]] == []


def test_the_generic_comparison_reaches_the_handlers() -> None:
    """The comparison would hold trivially if both sides were refused at the door: the person passes a good part of the
    routes, and no route answers with a fault of the hub."""
    routes = sorted(table.ENTRIES - table.EXCEPTED - set(LAST), key=_order)
    with staged("admin", as_agent=False) as stage:
        answers = _sent(stage, routes)
    assert {route: answer for route, answer in answers.items() if answer[0] >= 500 and answer[0] != 503} == {}
    assert sum(status < 300 for status, _body in answers.values()) >= 40


def _named(name: str) -> Any:
    repair = table.PENDING.get(name)
    marks = [] if repair is None else [pytest.mark.xfail(strict=True, raises=Unequal, reason=repair)]
    return pytest.param(name, marks=marks)


def test_every_case_of_the_table_is_played() -> None:
    assert set(cases.CASES) == set(table.CASES)


@pytest.mark.parametrize("name", [_named(name) for name in sorted(cases.CASES)])
def test_the_agent_does_what_its_person_does_with_the_same_outcome(name: str) -> None:
    """The same steps by the person and by the person's agent: every answer and everything the hub keeps is equal,
    apart from who is named as the author. The person's steps all succeed and are the routes the table names."""
    case = cases.CASES[name]
    with staged(case.by, as_agent=False) as stage:
        case.play(stage)
        person, kept = stage.answers(), stage.state(case.own)
    assert [answer for answer in person if answer[1] >= 300] == []
    assert {route for route, _status, _body in person} == set(table.CASES[name])
    broken: Exception | None = None
    with staged(case.by, as_agent=True) as stage:
        try:
            case.play(stage)
        except Exception as error:  # a step that needed the answer of a refused one; the answers below say which
            broken = error
        agent, kept_after = stage.answers(), stage.state(case.own)
    if agent != person:
        pairs = [{"person": left, "agent": right} for left, right in zip(person, agent, strict=False) if left != right]
        raise Unequal(f"{len(person)} answers for the person, {len(agent)} for the agent; different: {pairs}")
    if broken is not None:
        raise broken
    different = [line for line in compare_state(kept, kept_after) if line.partition(":")[0] not in case.apart]
    if different:
        raise Unequal("the hub keeps something else after the agent:\n" + "\n".join(different))
