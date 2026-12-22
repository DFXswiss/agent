"""The working mode `coordinator` as the chosen default of `task create` (ADR-1417 addendum "The chosen default",
contracts/changes/COORDINATOR-DEFAULT.md) against the hub double: while the hub has `coordinator_default` on the
command names `coordinator` with the task, once, unless `--no-coordinator`; off, or on a hub before the switch, only
the modes given go with the task."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import attachments, tasks

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg
from .test_attachments import Store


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


def test_the_default_s_second_request_uploads_no_file_twice(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2041 at f2abe19: on the session agent's refusal the task is sent once more with the same task ID,
    the same sealed events and the same files - each file sealed, uploaded and committed once, before the first
    request, and named by the prompt of the task that is created."""
    hub.features = {"work_management": True, "coordinator_default": True}
    store = Store(hub)
    wg = default_wg(hub, account)
    files = [
        attachments.Blob("a.txt", "text/plain", b"first file", "a.txt"),
        attachments.Blob("b.txt", "text/plain", b"two", "b.txt"),
    ]
    monkeypatch.setattr(tasks, "attached", lambda _account, _references: files)
    original = hub.r_task_create

    def as_session(request: Any, body: Any) -> tuple[int, Any]:
        if "modes" in body:
            return 403, {"error": "mode_needs_instruction"}
        return original(request, body)

    hub.override("r_task_create", as_session)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Look", "--attach", "ref")
    assert code == 0, created
    assert len(store.commits) == 2  # each file once
    assert len(store.chunks) == 2
    first, second = [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    assert first["modes"] == ["coordinator"]
    assert "modes" not in second
    assert (first["task_id"], first["events"]) == (second["task_id"], second["events"])  # the same sealed request
    assert created["task_id"] == second["task_id"]
    assert "modes" not in created


def test_a_switch_that_cannot_be_read_creates_the_task_without_the_default_and_says_so(
    tool: Tool, hub: HubFake, account: User, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review 2 of #2041 at a4736c1: a failed read of `GET /v1/config` never fails a creation that succeeds without the
    default; the task is created with the modes given, and the answer and one line on stderr say that the default was
    left out, with the read's error code."""
    wg = default_wg(hub, account)
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    capsys.readouterr()
    seen = len(hub.requests)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")
    assert code == 0, created
    assert _created_modes(hub) == ["test"]
    assert _posts(hub, seen) == 1
    assert created["warning"] == {"code": "coordinator_default_unread", "read_error": "unavailable"}
    printed = capsys.readouterr().err.splitlines()
    assert printed == [
        "agent-platform: the hub's switch coordinator_default could not be read (unavailable);"
        " the task is created without the default coordinator"
    ]
    # declined, the switch is not read, and nothing is said
    code, created = tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")
    assert code == 0, created
    assert "warning" not in created
    assert capsys.readouterr().err == ""


def test_a_switch_read_without_a_code_of_the_hub_names_the_tool_s_own_code(
    tool: Tool, hub: HubFake, account: User, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reviews of #2041 at 759190b and ce03e17: a read of the switch that fails without an error code of the hub - an
    answer the tool cannot take as the hub's refusal, so no `hub_error` - still creates the task with the modes given,
    and the warning and the line name the tool's own error code. The switch read is the tool's own (`enabled`, through
    the signed `GET /v1/config`); only the hub double answers that one path with a failure."""
    wg = default_wg(hub, account)
    hub.override("r_config", lambda request, body: (500, {"error": "no_code_of_the_hub"}))
    capsys.readouterr()
    code, created = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")
    assert code == 0, created
    assert _created_modes(hub) == ["test"]
    warning = created["warning"]
    assert warning["code"] == "coordinator_default_unread"
    assert warning["read_error"] == "hub_refused"  # the tool's own code: the hub named none it knows
    assert capsys.readouterr().err.splitlines() == [
        "agent-platform: the hub's switch coordinator_default could not be read (hub_refused);"
        " the task is created without the default coordinator"
    ]


def test_a_switch_that_was_read_gives_no_warning(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    for features in ({"coordinator_default": True}, {"coordinator_default": False}):
        hub.features = features
        code, created = tool.run("task", "create", "--wg", wg, "--text", "x")
        assert code == 0, created
        assert "warning" not in created
