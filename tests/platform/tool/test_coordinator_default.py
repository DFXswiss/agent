"""The working mode `coordinator` as the organization's default of `task create` (ADR-1417 addenda "The chosen default"
and "The default is a setting", contracts/changes/COORDINATOR-DEFAULT.md) against the hub double: while the
organization's `default_modes` names it the command names `coordinator` with the task, once, unless `--no-coordinator`;
while the setting is empty, or the hub does not serve it, only the modes given go with the task."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import attachments, tasks

from .conftest import Tool
from .fakes.handling import DEFAULTS
from .hubfake import HubFake, User
from .seeding import default_wg, private_org
from .test_attachments import Store


@pytest.fixture
def on(hub: HubFake) -> HubFake:
    """The hub that serves the organization's setting; nobody has set it."""
    hub.features = {"work_management": True, "task_handling": True}
    return hub


def _set(tool: Tool, value: str = "coordinator") -> None:
    """An admin sets the organization's default modes."""
    code, saved = tool.run("org", "task-handling", "--set", f"default_modes={value}")
    assert code == 0, saved


def _created_modes(hub: HubFake) -> Any:
    bodies = [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    return bodies[-1].get("modes")


def _reads(hub: HubFake, seen: int) -> int:
    return [(r.method, r.path.rsplit("/", 1)[-1]) for r in hub.requests[seen:]].count(("GET", "task-handling"))


def _posts(hub: HubFake, seen: int) -> int:
    return [(r.method, r.path) for r in hub.requests[seen:]].count(("POST", "/v1/tasks"))


def test_a_new_task_has_no_coordinator_until_an_admin_sets_the_default(tool: Tool, on: HubFake, account: User) -> None:
    """The default value is none; an admin's change applies to the next task without a deployment, and back."""
    wg = default_wg(on, account)
    seen = len(on.requests)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert code == 0, created
    assert _created_modes(on) is None
    assert "warning" not in created
    assert _reads(on, seen) == 1
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")[0] == 0
    assert _created_modes(on) == ["test"]
    _set(tool)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert code == 0, created
    assert _created_modes(on) == ["coordinator"]
    assert "warning" not in created
    _set(tool, "none")
    assert tool.run("task", "create", "--wg", wg, "--text", "Build it")[0] == 0
    assert _created_modes(on) is None


def test_task_create_names_the_coordinator_once_and_the_person_may_decline_it(
    tool: Tool, on: HubFake, account: User
) -> None:
    wg = default_wg(on, account)
    _set(tool)
    # named once, also when the person names it too, and beside the modes the person gives
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "coordinator")[0] == 0
    assert _created_modes(on) == ["coordinator"]
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test", "--auto-merge")[0] == 0
    assert _created_modes(on) == ["test", "auto_merge", "coordinator"]
    # the person declines it: only what is given goes, and the setting is not read
    seen = len(on.requests)
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")[0] == 0
    assert _created_modes(on) is None
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator", "--mode", "test")[0] == 0
    assert _created_modes(on) == ["test"]
    assert _reads(on, seen) == 0


@pytest.mark.parametrize("features", [{"work_management": True, "coordinator_default": True}, None])
def test_a_hub_that_does_not_serve_the_setting_has_no_default(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    """`404 not_found` - task handling off, or a hub from before it - is no failed read: no default and no warning. The
    former switch `coordinator_default` of an older hub is not read."""
    hub.features = features
    wg = default_wg(hub, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert code == 0, created
    assert _created_modes(hub) is None
    assert "warning" not in created


def test_an_answer_without_the_default_modes_has_no_default(tool: Tool, on: HubFake, account: User) -> None:
    """A hub from before the field answers the four values."""
    before = {name: value for name, value in DEFAULTS.items() if name != "default_modes"}
    answer = {"settings": before, "defaults": before, "stored": False, "set_at": None}
    on.hooks[("GET", f"/v1/orgs/{private_org(on, account)}/task-handling")] = lambda body, request: (200, answer)
    code, created = tool.run("task", "create", "--wg", default_wg(on, account), "--text", "Build it")
    assert code == 0, created
    assert _created_modes(on) is None
    assert "warning" not in created


def test_the_default_never_fails_a_creation_of_an_agent_that_acts_as_a_session(
    tool: Tool, on: HubFake, account: User
) -> None:
    """A main orchestrator made from a session may not choose a mode: the hub refuses the whole creation with
    `mode_needs_instruction` (`agent_hub.modes.choice.person_choice`, tested in
    tests/platform/hub/modes/test_routes.py). The default's `coordinator` then goes, and the task is created with the
    modes given; a `coordinator` the person named stays refused, and so does every other failure."""
    _set(tool)
    wg = default_wg(on, account)
    original = on.r_task_create

    def as_session(request: Any, body: Any) -> tuple[int, Any]:
        if "modes" in body:
            return 403, {"error": "mode_needs_instruction"}
        return original(request, body)

    on.override("r_task_create", as_session)
    seen = len(on.requests)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Build it")
    assert (code, [item["step"] for item in created["refused"]]) == (1, ["mode"]), created  # the mode it left out
    assert _created_modes(on) is None
    assert _posts(on, seen) == 2  # the refused one created nothing, the second one the task
    seen = len(on.requests)
    refused = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "coordinator")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "mode_needs_instruction")
    assert _posts(on, seen) == 1
    seen = len(on.requests)
    refused = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")[1]
    assert refused["reason"] == "mode_needs_instruction"
    assert _posts(on, seen) == 2  # the default went, the person's own mode stays refused
    on.override("r_task_create", lambda request, body: (503, {"error": "unavailable"}))
    seen = len(on.requests)
    failed = tool.run("task", "create", "--wg", wg, "--text", "x")[1]
    assert failed["hub_error"] == "unavailable"
    assert _posts(on, seen) == 1  # another failure is not repeated


def test_the_default_s_second_request_uploads_no_file_twice(
    tool: Tool, on: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2041 at f2abe19: on the session agent's refusal the task is sent once more with the same task ID,
    the same sealed events and the same files - each file sealed, uploaded and committed once, before the first
    request, and named by the prompt of the task that is created."""
    _set(tool)
    store = Store(on)
    wg = default_wg(on, account)
    files = [
        attachments.Blob("a.txt", "text/plain", b"first file", "a.txt"),
        attachments.Blob("b.txt", "text/plain", b"two", "b.txt"),
    ]
    monkeypatch.setattr(tasks, "attached", lambda _account, _references: files)
    original = on.r_task_create

    def as_session(request: Any, body: Any) -> tuple[int, Any]:
        if "modes" in body:
            return 403, {"error": "mode_needs_instruction"}
        return original(request, body)

    on.override("r_task_create", as_session)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Look", "--attach", "ref")
    assert (code, [item["step"] for item in created["refused"]]) == (1, ["mode"]), created
    assert len(store.commits) == 2  # each file once
    assert len(store.chunks) == 2
    first, second = [json.loads(r.raw) for r in on.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    assert first["modes"] == ["coordinator"]
    assert "modes" not in second
    assert (first["task_id"], first["events"]) == (second["task_id"], second["events"])  # the same sealed request
    assert created["task_id"] == second["task_id"]
    assert "modes" not in created


# a refusal of the hub, one without a code the tool knows, and an answer that is not the setting
FAILED_READS = [
    ((503, {"error": "unavailable"}), "unavailable"),
    ((500, {"error": "no_code_of_the_hub"}), "hub_refused"),
    ((200, {"settings": {}}), "hub_refused"),
]


@pytest.mark.parametrize("failed", FAILED_READS)
def test_a_setting_that_cannot_be_read_creates_the_task_without_the_default_and_says_so(
    tool: Tool,
    on: HubFake,
    account: User,
    capsys: pytest.CaptureFixture[str],
    failed: tuple[tuple[int, Any], str],
) -> None:
    """A failed read of the setting never fails a creation that succeeds without the default: the task is created with
    the modes given, and the answer and one line on stderr say that the default was left out, with the hub's error code
    where it named one, else the tool's own."""
    answer, code_named = failed
    _set(tool)
    wg = default_wg(on, account)
    on.hooks[("GET", f"/v1/orgs/{private_org(on, account)}/task-handling")] = lambda body, request: answer
    capsys.readouterr()
    seen = len(on.requests)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "x", "--mode", "test")
    assert (code, created["error"]) == (1, "partly_refused"), created
    assert [item["step"] for item in created["refused"]] == ["default_modes"]
    assert _created_modes(on) == ["test"]
    assert _posts(on, seen) == 1
    assert created["warning"] == {"code": "default_modes_unread", "read_error": code_named}
    assert capsys.readouterr().err.splitlines() == [
        f"agent-platform: the organization's default working modes could not be read ({code_named});"
        " the task is created without them"
    ]
    # declined, the setting is not read, and nothing is said
    code, created = tool.run("task", "create", "--wg", wg, "--text", "x", "--no-coordinator")
    assert code == 0, created
    assert "warning" not in created
    assert capsys.readouterr().err == ""
