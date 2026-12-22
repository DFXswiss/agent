"""The hard lifetime of a test or CI VM (ADR-1849, `agent_hub.sessions.run_lifetime`): the device state names the bound
and its windows while the switch `run_vm_lifetime` is on and null while it is off, in the form of the device state's
contract, and the runner reads exactly that value."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from agent_hub.features import OFF, RUN_VM_LIFETIME, Switches
from agent_hub.sessions import run_lifetime
from agent_runner.workvm import lifetime

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({RUN_VM_LIFETIME}))


def test_the_policy_while_the_switch_is_on() -> None:
    assert run_lifetime.policy(ON) == {"limit_seconds": 5400, "finalize_seconds": 60, "teardown_seconds": 60}


def test_no_policy_while_the_switch_is_off() -> None:
    assert run_lifetime.policy(OFF) is None
    assert run_lifetime.policy(Switches("prd")) is None
    assert run_lifetime.policy(None) is None


def test_the_policy_follows_the_contract_and_the_runner_reads_it() -> None:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"][lifetime.FIELD]
    validator = jsonschema.Draft202012Validator(schema)
    named = run_lifetime.policy(ON)
    validator.validate(named)
    validator.validate(None)
    assert lifetime.of({lifetime.FIELD: named}) == lifetime.Policy(5400, 60, 60)
    assert lifetime.of({lifetime.FIELD: None}) is None
    for refused in (
        5400,
        {"limit_seconds": 5400},
        {"limit_seconds": 5401, "finalize_seconds": 60, "teardown_seconds": 60},
        {"limit_seconds": 5400, "finalize_seconds": 0, "teardown_seconds": 60},
        {"limit_seconds": "5400", "finalize_seconds": 60, "teardown_seconds": 60},
        {**(named or {}), "more": 1},
    ):
        assert not validator.is_valid(refused), refused
