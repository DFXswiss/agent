"""The guard of new routes: every writing route the hub registers for a person has its entry in the parity table of the
person's agent with full access (`tests/platform/hub/agents/route_parity_table.py`).

The table is compared with the hub's own route registry, so a route added later fails here, in the light checks of its
own pull request, until its author decided how the agent is treated there: like the person (a parity case or the generic
comparison), or differently because a written decision says so. The requests themselves are sent to the real hub by
`tests/platform/hub/agents/test_agent_person_parity_routes.py`.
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
    assert sorted(table.DEEP & table.EXCEPTED) == []
    assert sorted(table.BASELINE & (table.DEEP | table.EXCEPTED)) == []
    assert set(table.OWN_SIGN_IN) <= table.BASELINE


def test_the_exceptions_are_those_of_the_gate() -> None:
    """The gate of the hub refuses exactly the routes the table names; an exception added in the code alone fails."""
    gate = {f"{method} {path}" for method, path in (*scope.EXCEPTIONS, *scope.ORCHESTRATOR_EXCEPTIONS)}
    assert set(table.EXCEPTIONS) == gate
    assert not set(table.HANDLER) & gate


def _decisions() -> list[table.Decision]:
    refusals = [*table.EXCEPTIONS.values(), *table.HANDLER.values(), *table.AGENT_ONLY.values()]
    return list(dict.fromkeys([*(item.decision for item in refusals), *(item.decision for item in table.LIMITS)]))


@pytest.mark.parametrize("decision", _decisions(), ids=lambda decision: Path(decision.document).stem)
def test_every_difference_names_a_written_decision(decision: table.Decision) -> None:
    text = (ROOT / "docs" / "platform" / decision.document).read_text(encoding="utf-8")
    assert decision.names in text
    assert len(decision.protects) > 20


@pytest.mark.parametrize("limit", table.LIMITS, ids=lambda limit: limit.when)
def test_every_limit_of_a_kind_of_request_has_its_proof(limit: table.Limit) -> None:
    assert set(limit.routes) <= table.DEEP | table.BASELINE
    path, name = limit.proof.split("::", 1)
    assert re.search(rf"^def {re.escape(name)}\(", (ROOT / path).read_text(encoding="utf-8"), re.MULTILINE)


def test_every_pending_case_names_its_repair() -> None:
    assert set(table.PENDING) <= set(table.CASES)
    assert all(re.search(r"#\d+", repair) for repair in table.PENDING.values())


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
    missing = sorted(signed - table.DEEP - table.EXCEPTED)
    assert missing == [], f"{missing}: a route that takes a signature needs a parity case. {table.HOW_TO_COVER}"
