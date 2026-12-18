"""The rule of direct GitHub access (ADR-1695, `agent_hub.sessions.github_rule`): the device state names it while the
switch `github_hub_only` is on and null while it is off, in the form of the device state's contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from agent_hub.features import GITHUB_HUB_ONLY, OFF, Switches
from agent_hub.sessions import github_rule

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({GITHUB_HUB_ONLY}))


def test_the_rule_while_the_switch_is_on() -> None:
    found = github_rule.rule(ON)
    assert found is not None
    assert found["programs"] == [list(words) for words in github_rule.PROGRAMS]
    assert found["exempt"] == list(github_rule.EXEMPT)
    assert found["text"] == [list(words) for words in github_rule.TEXT]
    assert found["hosts"] == list(github_rule.HOSTS)
    assert found["operations"] == list(github_rule.OPERATIONS)
    assert json.loads(json.dumps(found)) == found  # the device state carries it as JSON


def test_no_rule_while_the_switch_is_off() -> None:
    assert github_rule.rule(OFF) is None
    assert github_rule.rule(Switches("prd")) is None
    assert github_rule.rule(None) is None


def test_the_lists_are_well_formed() -> None:
    for programs in (github_rule.PROGRAMS, github_rule.TEXT):
        assert len(set(programs)) == len(programs)
        assert all(words and all(words) and len(words) <= 8 for words in programs)
    assert not {words[0] for words in github_rule.PROGRAMS} & {words[0] for words in github_rule.TEXT}
    assert len(set(github_rule.HOSTS)) == len(github_rule.HOSTS)
    assert all(host == host.lower() and "." in host for host in github_rule.HOSTS)
    # no host lies below another one: each names itself and every host below it
    assert not [a for a in github_rule.HOSTS for b in github_rule.HOSTS if a != b and a.endswith("." + b)]
    assert all(name.startswith("github.") for name in github_rule.OPERATIONS)
    assert "github.merge" not in github_rule.OPERATIONS  # sessions never merge (ADR-1433)


def test_the_rule_follows_the_contract_of_the_device_state() -> None:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"]["github_rule"]
    validator = jsonschema.Draft202012Validator(schema)
    found = github_rule.rule(ON)
    validator.validate(found)
    validator.validate(None)
    assert found is not None
    assert not validator.is_valid({key: value for key, value in found.items() if key != "hosts"})
    assert not validator.is_valid({**found, "programs": [[]]})
    assert not validator.is_valid({**found, "hosts": []})
    assert not validator.is_valid({**found, "more": 1})
