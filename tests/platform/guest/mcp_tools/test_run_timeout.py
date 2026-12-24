"""The longest time limit a test run may ask for (`agent_guest.run_timeout`, ADR-1849 addendum of 2026-12-24): the
guest refuses a `timeout_seconds` above the work time of the run's VM before it forwards the call, the runner refuses it
again with the same code and sentence, and both take the limit itself; the value is the hub's and the contract's."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import run_timeout
from agent_guest.mcp_tools import request_operation
from agent_guest.schema import SchemaSet
from agent_hub.sessions import run_lifetime
from agent_runner.operations import checks
from agent_runner.operations.failures import CheckFailed
from agent_runner.operations.settings import DEFAULTS

REPO_ROOT = Path(__file__).resolve().parents[4]
TEST_RUN = {"kind": "unit", "command": "pytest tests/test_x.py"}
SENTENCE = (
    "A test run may ask for at most 5280 seconds (timeout_seconds): its VM lives 90 minutes from its allocation, and"
    " its last 2 minutes are kept for the output and the deletion (ADR-1849)."
)
REFUSED = {"code": "params_invalid", "message": SENTENCE, "pointers": ["/params/timeout_seconds"]}


def _runner(params: dict[str, Any]) -> dict[str, Any]:
    request = checks.CheckRequest(
        op_type="test.run", params=params, settings=DEFAULTS, connected=False, task_commits=frozenset()
    )
    return checks.check(request)


def test_the_limit_is_the_hub_s_and_the_contract_s() -> None:
    assert run_timeout.MAX_SECONDS == run_lifetime.TIMEOUT_MAX_SECONDS == 5280
    contract = json.loads((REPO_ROOT / "contracts" / "ops" / "test.run.params.json").read_text(encoding="utf-8"))
    assert contract["properties"]["timeout_seconds"]["maximum"] == run_timeout.MAX_SECONDS
    assert run_timeout.SENTENCE == SENTENCE
    assert run_timeout.SENTENCE.isascii()
    assert run_timeout.SENTENCE.isprintable()


@pytest.mark.parametrize("timeout", [1, 3600, 5280])
def test_a_run_up_to_the_limit_passes_the_guest_and_the_runner(schemas: SchemaSet, timeout: int) -> None:
    params = {**TEST_RUN, "timeout_seconds": timeout}
    assert run_timeout.operation_error("test.run", params) is None
    assert request_operation.local_check(schemas, "test.run", params) is None
    assert _runner(params)["timeout_seconds"] == timeout


@pytest.mark.parametrize("timeout", [5281, 5400, 86400])
def test_a_run_above_the_limit_is_refused_with_the_limit_by_both(schemas: SchemaSet, timeout: int) -> None:
    params = {**TEST_RUN, "timeout_seconds": timeout}
    assert request_operation.local_check(schemas, "test.run", params) == REFUSED
    with pytest.raises(CheckFailed) as refused:
        _runner(params)
    assert (refused.value.code, refused.value.pointers, refused.value.message) == (
        REFUSED["code"],
        REFUSED["pointers"],
        SENTENCE,
    )


def test_an_older_guest_s_call_is_refused_by_the_runner() -> None:
    """An older guest's contract takes up to 86400 and forwards the call (`local_check:"passed"` is a hint); the runner
    repeats the formal checks and refuses it with the same sentence."""
    with pytest.raises(CheckFailed) as refused:
        _runner({**TEST_RUN, "timeout_seconds": 7200})
    assert refused.value.message == SENTENCE


@pytest.mark.parametrize("value", [0, True, "5281", 52.8])
def test_another_form_is_the_schema_s(schemas: SchemaSet, value: object) -> None:
    """Only a whole number above the limit gets the sentence; another wrong form keeps the general refusal."""
    params = {**TEST_RUN, "timeout_seconds": value}
    assert run_timeout.operation_error("test.run", params) is None
    error = request_operation.local_check(schemas, "test.run", params)
    assert error is not None
    assert error["message"] == "The parameters do not match the operation type."
    with pytest.raises(CheckFailed) as refused:
        _runner(params)
    assert refused.value.message == "The parameters do not match the operation type."


def test_the_contract_names_the_fields_of_params_test_run() -> None:
    """The closed properties next to the `$ref` name exactly the fields of `params_test_run`, so a field added there
    is added here too and no request field is refused by the narrowing alone."""
    ops = REPO_ROOT / "contracts" / "ops"
    contract = json.loads((ops / "test.run.params.json").read_text(encoding="utf-8"))
    shared = json.loads((ops / "objects.json").read_text(encoding="utf-8"))["$defs"]["params_test_run"]
    assert contract["$ref"] == "objects.json#/$defs/params_test_run"
    assert contract["additionalProperties"] is False
    assert set(contract["properties"]) == set(shared["properties"])
    assert {name for name, schema in contract["properties"].items() if schema} == {"timeout_seconds"}


def test_every_field_still_passes_and_an_unknown_one_is_refused(schemas: SchemaSet) -> None:
    params = {**TEST_RUN, "cwd": "/workspace/repo", "timeout_seconds": 5280, "cpus": 1}
    assert request_operation.local_check(schemas, "test.run", params) is None
    error = request_operation.local_check(schemas, "test.run", {**params, "zz_unexpected": 1})
    assert error is not None
    assert error["code"] == "params_invalid"


def test_other_operations_are_not_checked() -> None:
    assert run_timeout.operation_error("host.exec", {"command": "ls", "timeout_seconds": 6000}) is None
    assert run_timeout.operation_error("test.run", TEST_RUN) is None
