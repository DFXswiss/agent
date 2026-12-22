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
    assert _created_modes(hub) == ["test", "coordinator", "auto_merge"]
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


def test_a_hub_that_cannot_be_asked_is_no_switched_off_one(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    failed = tool.run("task", "create", "--wg", wg, "--text", "x")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "unavailable")
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")[0] == 0
