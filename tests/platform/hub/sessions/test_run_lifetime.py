"""The hard lifetime of a test or CI VM (ADR-1849, `agent_hub.sessions.run_lifetime`): the device state names 5400
while the switch `run_vm_lifetime` is on and null while it is off, in the form of the device state's contract, and the
runner reads exactly that value."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from agent_hub.features import OFF, RUN_VM_LIFETIME, Switches, load
from agent_hub.sessions import run_lifetime
from agent_runner.workvm import lifetime

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({RUN_VM_LIFETIME}))


def test_the_bound_while_the_switch_is_on() -> None:
    assert run_lifetime.seconds(ON) == 5400 == run_lifetime.SECONDS == lifetime.HARD_CAP_SECONDS


def test_no_bound_while_the_switch_is_off() -> None:
    assert run_lifetime.seconds(OFF) is None
    assert run_lifetime.seconds(Switches("prd")) is None
    assert run_lifetime.seconds(None) is None


def test_the_switch_ships_off_in_every_environment() -> None:
    """No environment switches the bound on with this change; a person does with one line (ADR-1849)."""
    switches = load().switches[RUN_VM_LIFETIME]
    assert set(switches.values()) == {False}


def test_the_bound_follows_the_contract_and_the_runner_reads_it() -> None:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"][lifetime.FIELD]
    validator = jsonschema.Draft202012Validator(schema)
    for value in (run_lifetime.seconds(ON), None, lifetime.MIN_SECONDS):
        validator.validate(value)
        assert lifetime.of({lifetime.FIELD: value}) == value
    for refused in (lifetime.MIN_SECONDS - 1, 5401, 86400, "5400", True):
        assert not validator.is_valid(refused), refused
