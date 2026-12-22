"""The working mode `coordinator` as the chosen default of `task create` (ADR-1417 addendum "The chosen default",
contracts/changes/COORDINATOR-DEFAULT.md) against the hub double: while the hub has `coordinator_default` on the
command names `coordinator` with the task, once, unless `--no-coordinator`; off, or on a hub before the switch, only
the modes given go with the task."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg


def _created_modes(hub: HubFake) -> Any:
    bodies = [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    return bodies[-1].get("modes")


def _configs(hub: HubFake, seen: int) -> int:
    return [(r.method, r.path) for r in hub.requests[seen:]].count(("GET", "/v1/config"))


def test_task_create_names_the_coordinator_while_the_switch_is_on(tool: Tool, hub: HubFake, account: User) -> None:
    hub.features = {"work_management": True, "coordinator_default": True}
    wg = default_wg(hub, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert code == 0, created
    assert _created_modes(hub) == ["coordinator"]
    # named once, also when the person names it too, and beside the modes the person gives
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "coordinator")[0] == 0
    assert _created_modes(hub) == ["coordinator"]
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test", "--auto-merge")[0] == 0
    assert _created_modes(hub) == ["test", "auto_merge", "coordinator"]
    # the person declines it: only what is given goes, and the hub's switch is not asked for it
    seen = len(hub.requests)
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")[0] == 0
    assert _created_modes(hub) is None
    assert _configs(hub, seen) == 0
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator", "--mode", "test")[0] == 0
    assert _created_modes(hub) == ["test"]


@pytest.mark.parametrize("features", [{"work_management": True}, {"coordinator_default": False}, None])
def test_task_create_names_only_the_given_modes_while_the_switch_is_off(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    """Off, a value that is not true, or a hub from before the switch (no `features`)."""
    hub.features = features
    wg = default_wg(hub, account)
    assert tool.run("task", "create", "--wg", wg, "--text", "Build it")[0] == 0
    assert _created_modes(hub) is None
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")[0] == 0
    assert _created_modes(hub) == ["test"]


def _posts(hub: HubFake, seen: int) -> int:
    return [(r.method, r.path) for r in hub.requests[seen:]].count(("POST", "/v1/tasks"))


def test_the_default_never_fails_a_creation_of_an_agent_that_acts_as_a_session(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A main orchestrator made from a session may not choose a mode: the hub refuses the whole creation with
    `mode_needs_instruction` (`agent_hub.modes.choice.person_choice`, tested in
    tests/platform/hub/modes/test_routes.py). The default's `coordinator` then goes, and the task is created with the
    modes given; a `coordinator` the person named stays refused, and so does every other failure."""
    hub.features = {"work_management": True, "coordinator_default": True}
    wg = default_wg(hub, account)
    original = hub.r_task_create

    def as_session(request: Any, body: Any) -> tuple[int, Any]:
        if "modes" in body:
            return 403, {"error": "mode_needs_instruction"}
        return original(request, body)

    hub.override("r_task_create", as_session)
    seen = len(hub.requests)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert code == 0, created
    assert _created_modes(hub) is None
    assert _posts(hub, seen) == 2  # the refused one created nothing, the second one the task
    seen = len(hub.requests)
    refused = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "coordinator")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "mode_needs_instruction")
    assert _posts(hub, seen) == 1
    seen = len(hub.requests)
    refused = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")[1]
    assert refused["reason"] == "mode_needs_instruction"
    assert _posts(hub, seen) == 2  # the default went, the person's own mode stays refused
    hub.override("r_task_create", lambda request, body: (503, {"error": "unavailable"}))
    seen = len(hub.requests)
    failed = tool.run("task", "create", "--wg", wg, "--text", "x")[1]
    assert failed["hub_error"] == "unavailable"
    assert _posts(hub, seen) == 1  # another failure is not repeated


def test_a_hub_that_cannot_be_asked_is_no_switched_off_one(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    failed = tool.run("task", "create", "--wg", wg, "--text", "x")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "unavailable")
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")[0] == 0
