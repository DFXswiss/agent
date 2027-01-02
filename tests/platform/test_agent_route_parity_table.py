"""The guard of new routes: every writing route the hub registers for a person has its entry in the parity table of the
person's agent with full access (`tests/platform/hub/agents/route_parity_table.py`).

The table is compared with the hub's own route registry, so a route added later fails here, in the light checks of its
own pull request, until its author covered it: with a parity case or with the generic comparison. There is no entry that
excepts a route (KONZEPT E-107). What the hub still keeps for the person is compared with ADR-4749 section 4 and with
the gate of the hub, so a step kept in the code alone fails here too. The requests themselves are sent to the real hub
by `tests/platform/hub/agents/test_agent_person_parity_routes.py`.
"""

from __future__ import annotations

import json
import posixpath
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from agent_hub.agents import scope
from tests.platform.hub.agents import route_parity_table as table

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
DECISION = ROOT / "docs/platform/adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md"
PARAM = re.compile(r"\{[^}]*\}")


@cache
def person_routes() -> frozenset[str]:
    return frozenset(route for route, auth in table.registered() if auth in table.PERSON_AUTH)


def uncovered(routes: frozenset[str], entries: frozenset[str]) -> list[str]:
    return sorted(routes - entries)


def test_every_writing_route_of_a_person_has_an_entry() -> None:
    assert len(person_routes()) > 200
    missing = uncovered(person_routes(), table.ENTRIES)
    assert missing == [], f"{missing}: {table.HOW_TO_COVER}"


def test_a_new_route_without_an_entry_is_found() -> None:
    new = "POST /v1/workgroups/{wg}/invented"
    assert uncovered(person_routes() | {new}, table.ENTRIES) == [new]


def test_every_entry_is_a_registered_route() -> None:
    assert sorted(table.ENTRIES - person_routes()) == []


def test_every_other_route_is_out_of_a_persons_reach_by_its_class() -> None:
    """Routes of devices, of the operator, of the agent's own pairing and of callers without a sign-in are told apart by
    the authentication class each declares, never by a list of routes."""
    classes = {auth for _route, auth in table.registered()}
    assert classes - table.PERSON_AUTH <= set(table.OTHER_AUTH)
    assert not set(table.OTHER_AUTH) & table.PERSON_AUTH


def test_a_route_has_one_kind_of_entry() -> None:
    assert sorted(table.BASELINE & table.DEEP) == []
    assert set(table.OWN_SIGN_IN) <= table.BASELINE


def test_a_route_compared_on_the_refusal_alone_is_named_once_and_only_in_the_baseline() -> None:
    named = [route for routes in table.REFUSALS.values() for route in routes]
    assert len(named) == len(set(named))
    assert sorted(set(named) - table.BASELINE) == []


def test_every_route_the_gate_keeps_is_a_kept_step() -> None:
    """A route the gate of the hub refuses to an agent is a defect with its row in `KEPT`, for every person and both
    agents; one added in the code alone fails. A step the agent signs itself (`scope.SELF_SIGNED`) is open: it has no
    such row, but a parity case. The agent of an ordinary session keeps being refused at every one of them."""
    gate = {f"{method} {path}" for method, path in (*scope.EXCEPTIONS, *scope.ORCHESTRATOR_EXCEPTIONS)}
    signed = {f"{method} {path}" for method, path in scope.SELF_SIGNED}
    whole = {
        route for row in table.KEPT if (row.agents, row.whole) == (table.AGENTS, table.ROLES) for route in row.routes
    }
    assert sorted(gate - signed - whole) == []
    assert sorted(signed - gate) == []
    assert sorted(signed & whole) == []
    assert sorted(signed - table.DEEP) == []
    assert sorted(gate - table.NOT_FOR_SESSIONS) == []


def test_an_open_step_is_kept_for_nobody_and_closed_to_sessions() -> None:
    """A step the person's agent with full access takes (`scope.FULL_ACCESS_STEPS`) is in no list of refused routes, has
    its parity case, and stays closed to the agent of an ordinary session."""
    opened = {f"{method} {path}" for method, path in scope.FULL_ACCESS_STEPS}
    assert not set(scope.FULL_ACCESS_STEPS) & {*scope.EXCEPTIONS, *scope.ORCHESTRATOR_EXCEPTIONS}
    assert sorted(opened & {route for row in table.KEPT for route in row.routes}) == []
    assert sorted(opened - table.DEEP) == []
    assert sorted(opened - table.NOT_FOR_SESSIONS) == []


def test_the_kept_steps_are_those_of_the_decision() -> None:
    """Every row of ADR-4749 section 4 is in `KEPT`, or `ELSEWHERE` says why no writing route shows it, and the
    reverse."""
    rows = re.findall(r"^- \*\*([A-D]\d+), ", DECISION.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(rows) == len(set(rows)) > 20
    steps = {row.step for row in table.KEPT}
    assert not steps & set(table.ELSEWHERE)
    assert {step for step in steps if not re.fullmatch(r"#\d+", step)} | set(table.ELSEWHERE) == set(rows)


@pytest.mark.parametrize("row", table.KEPT, ids=lambda row: f"{row.step}-{row.case}")
def test_a_kept_step_has_its_case(row: table.Kept) -> None:
    assert set(row.routes) <= set(table.CASES[row.case])
    assert row.routes
    assert row.agents
    assert row.why
    assert row.refused[0] in (403, 404, 409)
    assert set(row.at) <= set(row.routes)


def test_the_lists_of_the_other_callers_name_routes_of_the_table() -> None:
    assert sorted((table.NOT_FOR_SESSIONS | table.OWN_ACCOUNT | table.LAPTOP) - table.ENTRIES) == []


# --- what a caller signs ---


@cache
def _document(path: str) -> Any:
    return json.loads((CONTRACTS / path).read_text(encoding="utf-8"))


def _signed(path: str, node: Any, seen: set[tuple[str, str]]) -> bool:
    """Whether the schema `node` of the file `path`, or one it refers to, has a property `sig`."""
    if isinstance(node, list):
        return any(_signed(path, item, seen) for item in node)
    if not isinstance(node, dict):
        return False
    if "sig" in node.get("properties", {}):
        return True
    reference = node.get("$ref")
    if isinstance(reference, str) and _signed_reference(path, reference, seen):
        return True
    return any(_signed(path, value, seen) for key, value in node.items() if key != "$defs")


def _signed_reference(path: str, reference: str, seen: set[tuple[str, str]]) -> bool:
    file, _hash, pointer = reference.partition("#")
    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), file)) if file else path
    if (target, pointer) in seen:
        return False
    seen.add((target, pointer))
    node = _document(target)
    for part in pointer.strip("/").split("/"):
        node = node[part] if part else node
    return _signed(target, node, seen)


def signed_routes() -> frozenset[str]:
    """The routes of a person whose request contract holds a signature: the hub keeps its author."""
    names = {PARAM.sub("{}", route): route for route in person_routes()}
    found = set()
    for row in _document("api/INDEX.json")["endpoints"]:
        route = names.get(f"{row['method']} {PARAM.sub('{}', row['path'])}")
        if route is None or row["request"] is None or row["request_kind"] != "body":
            continue
        if _signed(row["request"], _document(row["request"]), set()):
            found.add(route)
    return frozenset(found)


def test_every_route_that_takes_a_signature_has_a_parity_case() -> None:
    """Where the caller signs, the hub sees the agent's own identity as the author and could take it for a stranger. The
    generic comparison cannot sign, so such a route is played with a valid signature of each side."""
    signed = signed_routes()
    assert {"POST /v1/events", "POST /v1/tasks", "PUT /v1/vault/items/{id}"} <= signed
    missing = sorted(signed - table.DEEP)
    assert missing == [], f"{missing}: a route that takes a signature needs a parity case. {table.HOW_TO_COVER}"
