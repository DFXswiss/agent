"""The most cores of a work VM (ADR-1836 and ADR-2054, `agent_hub.sessions.work_cap`): the device state names 1 while
the switch `work_vm_one_core` or `work_vm_one_core_all` is on and null while both are off, in the form of the device
state's contract; with `work_vm_one_core_all` the admission of work starts caps the kind `work`. The test VM of
`test.run` (scope and kind `run`) is never capped (corrected on 2026-12-24)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from agent_hub import vm_size
from agent_hub.features import OFF, TESTS_IN_RUN_VM, WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.sessions import work_cap

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("prd", frozenset({WORK_VM_ONE_CORE}))
ALL = Switches("prd", frozenset({WORK_VM_ONE_CORE_ALL}))
BOTH = Switches("dev", frozenset({WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL}))


def _active(name: str) -> dict[str, Any]:
    path = REPO_ROOT / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    schema: dict[str, Any] = active["properties"][name]
    return schema


def _work_start() -> jsonschema.Draft202012Validator:
    path = REPO_ROOT / "contracts" / "api" / "device-work-start.response.json"
    return jsonschema.Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def test_one_core_while_the_switch_is_on() -> None:
    assert work_cap.work_max_cpus(ON) == 1
    assert work_cap.work_max_cpus(Switches("dev", frozenset({WORK_VM_ONE_CORE, TESTS_IN_RUN_VM}))) == 1
    # the hub names the capped scopes; the test VM of test.run, the CI VM and a login VM are not among them
    assert work_cap.work_cap_scopes(ON) == ["task", "session", "browser"]
    assert not {"run", "ci", "login"} & set(work_cap.work_cap_scopes(ON) or [])
    assert not work_cap.all_work(ON)


@pytest.mark.parametrize("switches", [ALL, BOTH], ids=["alone", "with_work_vm_one_core"])
def test_every_work_vm_has_one_core_with_the_switch_of_all(switches: Switches) -> None:
    """ADR-2054: `work_vm_one_core_all` implies the cap, also while `work_vm_one_core` is off; the test VM of test.run,
    the CI VM and a login VM stay out."""
    assert work_cap.all_work(switches)
    assert work_cap.work_max_cpus(switches) == 1
    assert work_cap.work_cap_scopes(switches) == ["task", "session", "browser"]


def test_no_cap_while_the_switch_is_off() -> None:
    """The rollback: the one line of each switch off, and the class table applies again."""
    for switches in (OFF, Switches("prd"), Switches("dev", frozenset({TESTS_IN_RUN_VM})), None):
        assert work_cap.work_max_cpus(switches) is None
        assert work_cap.work_cap_scopes(switches) is None
        assert not work_cap.all_work(switches)
        assert work_cap.start_cap(switches, "work") is None


def test_the_cap_follows_the_contract_of_the_device_state() -> None:
    validator = jsonschema.Draft202012Validator(_active("work_max_cpus"))
    validator.validate(work_cap.work_max_cpus(ON))
    validator.validate(work_cap.work_max_cpus(ALL))
    validator.validate(work_cap.work_max_cpus(OFF))
    for wrong in (0, 2, 4, "1", True, 1.5):
        assert not validator.is_valid(wrong), wrong
    scopes = jsonschema.Draft202012Validator(_active("work_cap_scopes"))
    scopes.validate(work_cap.work_cap_scopes(ON))
    scopes.validate(work_cap.work_cap_scopes(ALL))
    scopes.validate(work_cap.work_cap_scopes(OFF))
    for bad in ([], [""], "task", [1]):
        assert not scopes.is_valid(bad), bad
    purpose = jsonschema.Draft202012Validator(_active("report_vm_purpose"))
    purpose.validate(work_cap.REPORT_VM_PURPOSE)
    assert not purpose.is_valid(False)
    scope = jsonschema.Draft202012Validator(_active("work_start_scope"))
    scope.validate(work_cap.WORK_START_SCOPE)
    assert not scope.is_valid(False)
    remains = jsonschema.Draft202012Validator(_active("report_run_remains"))
    remains.validate(work_cap.REPORT_RUN_REMAINS)
    assert not remains.is_valid(False)


def test_the_start_cap_holds_for_work_only_with_the_switch_of_all() -> None:
    """ADR-2054: the admission of work starts caps the kind `work` while `work_vm_one_core_all` is on; the kind `ci`
    never, and `work_vm_one_core` alone leaves the admission as it was (the runner applies that cap)."""
    assert work_cap.start_cap(ALL, "work") == 1
    assert work_cap.start_cap(BOTH, "work") == 1
    assert work_cap.start_cap(ALL, "ci") is None
    assert work_cap.start_cap(ALL, "run") is None  # the placed test run (ADR-1776): its test VM is no work VM
    assert work_cap.start_cap(BOTH, "run") is None
    assert work_cap.start_cap(ON, "work") is None
    assert work_cap.start_cap(None, "work") is None


@pytest.mark.parametrize("cpus", [2, 4, 8, 12, 16])
def test_the_refusal_names_the_rule_and_follows_the_contract(cpus: int) -> None:
    answer = work_cap.start_refused(cpus, work_cap.WORK_MAX_CPUS)
    assert answer["state"] == "impossible"
    assert answer["reason"] == work_cap.CAP == "cap"
    assert (answer["cpus"], answer["max_cpus"]) == (cpus, 1)
    message = answer["message"]
    assert work_cap.RULE in message
    assert "owner decision of 2026-12-22" in message
    assert "KONZEPT E-97" in message
    assert "ADR-2054" in message
    assert f"This start asks for {cpus}" in message
    assert message.startswith(vm_size.WORK_SENTENCE)
    assert "cpus=1" in message
    assert "test VM of test.run, which this rule does not cap" in message
    assert message.isascii()
    assert message.isprintable()
    assert len(message) <= 400
    _work_start().validate(answer)


def test_the_contract_keeps_the_cap_apart_from_the_disk() -> None:
    """The answer of reason `cap` names cores, the one of reason `disk` or `wait` names disk; neither takes the other's
    fields, and a cap answer for one core (never a refusal) is no valid answer."""
    validator = _work_start()
    refused = work_cap.start_refused(4, 1)
    assert not validator.is_valid({**refused, "cpus": 1})
    assert not validator.is_valid({**refused, "reason": "disk"})
    assert not validator.is_valid({**refused, "need_mib": 1})
    disk = {"state": "impossible", "reason": "disk", "need_mib": 1, "max_mib": None, "message": "m"}
    validator.validate(disk)
    assert not validator.is_valid({**disk, "reason": "cap"})
