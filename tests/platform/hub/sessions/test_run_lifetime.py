"""The hard lifetime of a test or CI VM (ADR-1849, `agent_hub.sessions.run_lifetime`): the device state names the bound
and its windows while the switch `run_vm_lifetime` is on and null while it is off, in the form of the device state's
contract, and the runner reads exactly that value; a test run, a CI check and a central build rule ask for at most the
work time of that VM (addendum of 2026-12-24)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from agent_guest import run_timeout
from agent_hub import vm_size as hub_vm_size
from agent_hub.automerge.rules import gate
from agent_hub.central import buildrule
from agent_hub.central.vectors import RULE
from agent_hub.features import OFF, RUN_VM_LIFETIME, Switches
from agent_hub.platform import cli
from agent_hub.sessions import run_lifetime
from agent_runner.ci import definition
from agent_runner.crypto.centralsecrets import buildrule as runner_buildrule
from agent_runner.operations import checks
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


# -- the time a request may ask for (addendum of 2026-12-24) ---------------------------------------------------------


def _contract(rel: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((REPO_ROOT / "contracts" / rel).read_text(encoding="utf-8"))
    return document


def test_one_maximum_for_a_test_run_a_ci_check_and_a_central_build() -> None:
    """The work time of a test or CI VM is the most a request may ask for, and every copy holds the hub's value."""
    most = run_lifetime.TIMEOUT_MAX_SECONDS
    assert most == run_lifetime.LIMIT_SECONDS - run_lifetime.FINALIZE_SECONDS - run_lifetime.TEARDOWN_SECONDS == 5280
    assert run_timeout.MAX_SECONDS == checks_most() == most
    assert definition.TIMEOUT_MAX == gate.TIMEOUT_MAX == most
    assert buildrule.TIMEOUT_RANGE == runner_buildrule.TIMEOUT_RANGE == (60, most)
    params = _contract("ops/test.run.params.json")
    assert params["properties"]["timeout_seconds"]["maximum"] == most
    post = _contract("api/platform-build-rules-post.request.json")["$defs"]
    assert {post[kind]["properties"]["timeout_seconds"]["maximum"] for kind in ("branch_rule", "external_rule")} == {
        most
    }
    assert str(most) in run_timeout.SENTENCE
    assert str(most) in definition.TIMEOUT_TOO_LONG
    assert str(most) in cli.TIMEOUT_TOO_LONG


def checks_most() -> int:
    """The highest `timeout_seconds` the runner's formal check of `test.run` takes."""
    rule = checks.TYPES["test.run"].fields["timeout_seconds"]
    return max(value for value in (5279, 5280, 5281, 86400) if rule(value))


def test_the_stored_forms_keep_their_bounds() -> None:
    """Stored records and requests from before stay readable: the whole parameters of older events, the stored form of a
    run and the build orders of the device state keep their former maxima."""
    objects = _contract("ops/objects.json")["$defs"]
    assert objects["params_test_run"]["properties"]["timeout_seconds"]["maximum"] == 86400
    assert objects["stored_params_test_run"]["properties"]["timeout_seconds"]["maximum"] == 86400
    state = json.dumps(_contract("api/device-state.response.json"))
    assert state.count('"timeout_seconds": {"type": "integer", "minimum": 60, "maximum": 21600}') == 3


@pytest.mark.parametrize("module", [buildrule, runner_buildrule])
def test_a_build_rule_at_the_limit_passes_and_one_above_is_refused(module: Any) -> None:
    """The hub and the central executor's copy take 5280 s and refuse 5281 s (`build_rule_invalid`), never cut."""
    assert module.rule_refusal({**RULE, "timeout_seconds": 5280}, hub_vm_size.ALL_SIZES) is None
    assert module.rule_refusal({**RULE, "timeout_seconds": 5281}, hub_vm_size.ALL_SIZES) == "build_rule_invalid"


def _rule_args(**changes: Any) -> argparse.Namespace:
    values = {name: RULE[name] for name in cli._option_names(cli.RULE_OPTIONS)}
    return argparse.Namespace(label="example-api-beta", remove=False, kind=None, **{**values, **changes})


def test_the_operator_command_names_the_limit_before_it_signs() -> None:
    found = cli.rule_of(_rule_args(timeout_seconds=5280))
    assert found is not None
    assert found["timeout_seconds"] == 5280
    with pytest.raises(cli.UsageError) as refused:
        cli.rule_of(_rule_args(timeout_seconds=5281))
    assert str(refused.value) == (
        "--timeout-seconds may be at most 5280: the build's VM lives 90 minutes from its allocation, and its last 2"
        " minutes are kept for the output and the deletion (ADR-1849)"
    )
