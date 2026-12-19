"""The most cores of an ordinary work VM (ADR-1836, `agent_hub.sessions.work_cap`): the device state names 1 while the
switch `work_vm_one_core` is on and null while it is off, in the form of the device state's contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from agent_hub.features import OFF, TESTS_IN_RUN_VM, WORK_VM_ONE_CORE, Switches
from agent_hub.sessions import work_cap

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("prd", frozenset({WORK_VM_ONE_CORE}))


def _active(name: str) -> dict[str, Any]:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"][name]
    return schema


def test_one_core_while_the_switch_is_on() -> None:
    assert work_cap.work_max_cpus(ON) == 1
    assert work_cap.work_max_cpus(Switches("dev", frozenset({WORK_VM_ONE_CORE, TESTS_IN_RUN_VM}))) == 1
    # the hub names the capped scopes; the test VM of test.run, the CI VM and a login VM are not among them
    assert work_cap.work_cap_scopes(ON) == ["task", "session", "browser"]
    assert not {"run", "ci", "login"} & set(work_cap.work_cap_scopes(ON) or [])


def test_no_cap_while_the_switch_is_off() -> None:
    """The rollback: the one line of the switch off, and the class table applies again."""
    for switches in (OFF, Switches("prd"), Switches("dev", frozenset({TESTS_IN_RUN_VM})), None):
        assert work_cap.work_max_cpus(switches) is None
        assert work_cap.work_cap_scopes(switches) is None


def test_the_cap_follows_the_contract_of_the_device_state() -> None:
    validator = jsonschema.Draft202012Validator(_active("work_max_cpus"))
    validator.validate(work_cap.work_max_cpus(ON))
    validator.validate(work_cap.work_max_cpus(OFF))
    for wrong in (0, 2, 4, "1", True, 1.5):
        assert not validator.is_valid(wrong), wrong
    scopes = jsonschema.Draft202012Validator(_active("work_cap_scopes"))
    scopes.validate(work_cap.work_cap_scopes(ON))
    scopes.validate(work_cap.work_cap_scopes(OFF))
    for wrong in ([], [""], "task", [1]):
        assert not scopes.is_valid(wrong), wrong
    purpose = jsonschema.Draft202012Validator(_active("report_vm_purpose"))
    purpose.validate(work_cap.REPORT_VM_PURPOSE)
    assert not purpose.is_valid(False)
