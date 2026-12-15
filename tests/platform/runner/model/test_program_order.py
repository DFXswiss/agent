"""The runner carries the hub's decision for a session of a further agent program (`Desired.program`, rule E-76):
the model and the family's allow-list go into the relay form unchanged, the tool lists into the guest's start; no
catalog of the first program and no model choice of the runner applies, and such a session never gets a provisioning
outside the relay form (no credential of its family exists on a runner)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import ordered, orders
from agent_runner.reconcile import wire
from agent_runner.sessions import desired as runner_desired

PROGRAM = {
    "model_id": None,
    "models_allowed": [{"model_id": "gemini-4-neon-medium", "context_window": 524288}],
    "permitted_kinds": ["read", "edit"],
    "disabled_tools": ["run_command"],
}
ENTRY = {
    "session_id": "01a1ee56-5e00-7001-8f1b-340691d99f01",
    "task_id": "01a1ee56-5e00-7002-8f1b-340691d99f02",
    "org_id": "01a1ee56-5e00-7003-8f1b-340691d99f03",
    "wg_id": "01a1ee56-5e00-7004-8f1b-340691d99f04",
    "state": "requested",
    "parent_session_id": None,
    "depth": 0,
    "owner_id": "01a1ee56-5e00-7005-8f1b-340691d99f05",
    "model_access_pref": "api_key",
    "model_id_pref": None,
    "vm_cpus": 4,
    "agent_program": "antigravity-cli",
    "program": PROGRAM,
}
ORDER = orders.parse({"seq": 1, "kind": "api_key", "source": "own", "wait": None, "cause": {"trigger": "start"}})


def test_the_hubs_program_is_read_and_carried_over() -> None:
    found = runner_desired.parse(ENTRY)
    assert found.program == runner_desired.Program(
        None, (("gemini-4-neon-medium", 524288),), ("read", "edit"), ("run_command",)
    )
    assert found.program.models() == PROGRAM["models_allowed"]
    assert runner_desired.program_fields(found)["tools"] == {
        "permitted_kinds": ["read", "edit"],
        "disabled_tools": ["run_command"],
    }
    assert ordered.models_allowed(SimpleNamespace(catalog=None), found, "api_key") == PROGRAM["models_allowed"]
    choice = ordered._served(SimpleNamespace(catalog=None), found, ORDER)  # no catalog is read
    assert (choice.access, choice.model_id) == ("api_key", None)
    assert runner_desired.parse({**ENTRY, "program": None}).program is None


@pytest.mark.parametrize(
    "broken",
    [
        {"models_allowed": []},
        {"models_allowed": [{"model_id": "m", "context_window": 0}]},
        {"permitted_kinds": ["Read"]},
        {"disabled_tools": "run_command"},
        {"model_id": 5},
    ],
)
def test_a_malformed_program_fails_the_list(broken: dict[str, Any]) -> None:
    with pytest.raises(wire.ResponseInvalid):
        runner_desired.parse({**ENTRY, "program": {**PROGRAM, **broken}})


def test_outside_the_relay_form_such_a_session_gets_no_provisioning() -> None:
    found = runner_desired.parse(ENTRY)
    env = SimpleNamespace(device_kind="org", desired=None, context=object(), catalog=None)
    with pytest.raises(ordered.Refused) as refused:
        asyncio.run(ordered.provide(env, found, ORDER))
    assert refused.value.reason == orders.ORDER_INVALID
