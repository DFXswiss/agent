"""The question rule of ADR-2194 on the hub (`agent_hub.sessions.question_rule`, the switch `work_through`): the device
state names it while the switch is on and null while it is off, in the form of the device state's contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from agent_hub.features import OFF, WORK_THROUGH, Switches
from agent_hub.sessions import question_rule

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({WORK_THROUGH}))


def test_the_rule_while_the_switch_is_on() -> None:
    found = question_rule.rule(ON)
    assert found == {"reasons": ["sign_in", "missing_access", "reserved_approval", "order_conflict", "security"]}
    assert found["reasons"] == list(question_rule.REASONS)
    assert json.loads(json.dumps(found)) == found  # the device state carries it as JSON


def test_no_rule_while_the_switch_is_off() -> None:
    assert question_rule.rule(OFF) is None
    assert question_rule.rule(Switches("prd")) is None
    assert question_rule.rule(Switches("dev", frozenset({"tests_in_run_vm"}))) is None
    assert question_rule.rule(None) is None


def _registry() -> Registry[Any]:
    resources = []
    for path in (REPO_ROOT / "contracts").rglob("*.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and isinstance(document.get("$id"), str):
            resources.append((document["$id"], Resource.from_contents(document, default_specification=DRAFT202012)))
    return Registry().with_resources(resources)


def test_the_rule_follows_the_contract_of_the_device_state() -> None:
    document = json.loads((REPO_ROOT / "contracts" / "api" / "device-state.response.json").read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema = {"$id": document["$id"], **active["properties"]["question_rule"]}
    validator = jsonschema.Draft202012Validator(schema, registry=_registry())
    validator.validate(question_rule.rule(ON))
    validator.validate(None)
    assert not validator.is_valid({"reasons": []})
    assert not validator.is_valid({"reasons": ["sign_in", "sign_in"]})
    assert not validator.is_valid({"reasons": ["Sign-In"]})
    assert not validator.is_valid({"reasons": ["sign_in"], "more": 1})
    assert not validator.is_valid({})
