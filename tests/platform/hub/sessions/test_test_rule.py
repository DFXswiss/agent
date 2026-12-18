"""The rule of agent tests that run in a test VM (ADR-1594, `agent_hub.sessions.test_rule`): the device state names it
while the switch `tests_in_run_vm` is on and null while it is off, in the form of the device state's contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from agent_hub.features import OFF, TESTS_IN_RUN_VM, Switches
from agent_hub.sessions import test_rule

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({TESTS_IN_RUN_VM}))


def test_the_rule_while_the_switch_is_on() -> None:
    found = test_rule.rule(ON)
    assert found is not None
    assert found["programs"] == [list(words) for words in test_rule.PROGRAMS]
    assert found["valued_options"] == list(test_rule.VALUED_OPTIONS)
    assert found["exempt"] == list(test_rule.EXEMPT)
    assert json.loads(json.dumps(found)) == found  # the device state carries it as JSON


def test_no_rule_while_the_switch_is_off() -> None:
    assert test_rule.rule(OFF) is None
    assert test_rule.rule(Switches("prd")) is None
    assert test_rule.rule(None) is None


def test_every_program_has_a_name_and_no_word_repeats() -> None:
    assert len(set(test_rule.PROGRAMS)) == len(test_rule.PROGRAMS)
    for words in test_rule.PROGRAMS:
        assert all(words)
        assert 1 <= len(words) <= 8
    assert not set(test_rule.EXEMPT) & {word for words in test_rule.PROGRAMS for word in words}


def test_the_rule_follows_the_contract_of_the_device_state() -> None:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"]["test_rule"]
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(test_rule.rule(ON))
    validator.validate(None)
    assert not validator.is_valid({"programs": [], "valued_options": []})
    assert not validator.is_valid({"programs": [[]], "valued_options": [], "exempt": []})
    assert not validator.is_valid({**(test_rule.rule(ON) or {}), "more": 1})
