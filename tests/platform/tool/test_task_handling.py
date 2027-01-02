"""How a task is handled in the agent tool (ADR-1012 section 5) against the hub double (`fakes/handling.py`):
`--handling` of `task create`, `task capture` and `task start`, `task handling --task --handling`, the handling in the
rows of `task show`, `task list` and `task overview`, `org task-handling [--org] [--set NAME=VALUE]`, and the hub's
switch `task_handling` in front of all of it (ADR-1012 section 6)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import handling, lookup
from agent_platform.cli import build_parser
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.handling import DEFAULTS
from .fakes.handling import handling as handling_state
from .hubfake import Hook, HubFake, Request, User
from .seeding import default_wg, new_task, private_org, reader

OPUS = str(DEFAULTS["session_model"])
"""DFX's executor and single-session model, as the fake's `DEFAULTS` mirror the hub's (`handling.settings.DEFAULTS`)."""
SONNET = "claude-sonnet-5-5"
FABLE = "claude-fable-5-2"
OFF = {
    "ok": False,
    "error": "hub_refused",
    "reason": "task_handling_off",
    "next": NEXT_FOR_REASON[("hub_refused", "task_handling_off")],
}


@pytest.fixture
def on(hub: HubFake) -> HubFake:
    """The hub with task handling switched on, set by the test."""
    hub.features = {"work_management": True, "task_handling": True}
    return hub


def _bodies(hub: HubFake, method: str, path: str) -> list[dict[str, Any]]:
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == (method, path)]


def _since(hub: HubFake, seen: int) -> list[tuple[str, str]]:
    return [(r.method, r.path) for r in hub.requests[seen:]]


def _written(hub: HubFake, seen: int) -> list[tuple[str, str]]:
    """The requests since `seen` that reach a route of the feature or write a task (the account's own reads and the
    upkeep around a command are left out)."""
    return [
        (method, path)
        for method, path in _since(hub, seen)
        if path.endswith(("/handling", "/task-handling", "/prompts", "/model"))
        or (method, path) == ("POST", "/v1/tasks")
    ]


def _row(hub: HubFake, task: str) -> dict[str, Any]:
    row: dict[str, Any] = hub.tasks[task]["task"]
    return row


def _answering(answer: tuple[int, Any]) -> Hook:
    """A hook that answers every request of its route with `answer`."""

    def hook(body: Any, request: Request) -> tuple[int, Any]:
        return answer

    return hook


# --- the switch ---


@pytest.mark.parametrize(
    "features", [{"work_management": True}, {"task_handling": False}, {"task_handling": "yes"}, None]
)
def test_every_new_option_and_command_is_refused_while_the_switch_is_off(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    """Off, a value that is not true, or a hub from before the switch: one sentence, and nothing but the hub's
    configuration is asked."""
    hub.features = features
    wg = default_wg(hub, account)
    org = private_org(hub, account)
    task = new_task(tool, wg)
    captured = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]["task_id"]
    seen = len(hub.requests)
    calls = [
        ("task", "create", "--wg", wg, "--text", "Fix it", "--handling", "orchestrator"),
        ("task", "capture", "--wg", wg, "--title", "Later", "--handling", "todo"),
        ("task", "start", "--task", captured, "--handling", "orchestrator"),
        ("task", "handling", "--task", task, "--handling", "orchestrator"),
        ("org", "task-handling", "--org", org),
        ("org", "task-handling", "--org", org, "--set", f"session_model={SONNET}"),
    ]
    for call in calls:
        code, refused = tool.run(*call)
        assert (code, refused) == (1, OFF), call
    assert _written(hub, seen) == []
    assert _since(hub, seen).count(("GET", "/v1/config")) == len(calls)
    assert str(OFF["next"]).startswith("Task handling (to-do only, one session or an orchestrator session")
    # the rows name no handling while it is off, though the hub's rows carry it
    assert _row(hub, task)["handling"] == "session"
    assert "handling" not in tool.run("task", "show", "--task", task)[1]["task"]
    assert all("handling" not in row for row in tool.run("task", "list", "--wg", wg)[1]["tasks"])
    assert all("handling" not in row for row in tool.run("task", "list", "--org", org)[1]["tasks"])


def test_the_switch_itself(tool: Tool, on: HubFake, account: User) -> None:
    assert handling.switched_off().to_json() == OFF
    on.override("r_config", lambda request, body: (200, {"features": ["task_handling"]}))
    wg = default_wg(on, account)
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "session")[1] == OFF
    # a hub that cannot be asked is not a switched-off one: its failure stays what it is
    on.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    failed = tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "session")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "unavailable")
    on.restore("r_config")
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "session")[0] == 0


# --- task create, task capture, task start ---


def test_task_create_sends_the_chosen_handling(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Coordinate it", "--handling", "orchestrator")
    assert code == 0, created
    assert created["handling"] == "orchestrator"
    assert _bodies(on, "POST", "/v1/tasks")[-1]["handling"] == "orchestrator"
    assert _row(on, created["task_id"])["handling"] == "orchestrator"
    single = tool.run("task", "create", "--wg", wg, "--text", "Do it", "--handling", "session")[1]
    assert (single["handling"], _row(on, single["task_id"])["handling"]) == ("session", "session")
    # without --handling nothing is sent; the hub applies the organization's preselection (DFX's default: session)
    plain = tool.run("task", "create", "--wg", wg, "--text", "Do it")[1]
    assert "handling" not in plain
    assert "handling" not in _bodies(on, "POST", "/v1/tasks")[-1]
    assert _row(on, plain["task_id"])["handling"] == "session"


def test_task_create_refuses_todo_before_anything_is_sent(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    seen = len(on.requests)
    code, refused = tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "todo")
    assert code == 1
    assert (refused["error"], refused["reason"], refused["allowed"]) == (
        "invalid_argument",
        "handling_invalid",
        ["session", "orchestrator"],
    )
    assert refused["next"].startswith("A task's handling is todo, session or orchestrator")
    assert _written(on, seen) == []
    assert ("GET", "/v1/config") not in _since(on, seen)
    # a value outside the three is the parser's refusal
    assert tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "many")[1]["error"] == "invalid_argument"


def test_the_hubs_refusal_of_a_handling_names_it(tool: Tool, on: HubFake, account: User) -> None:
    """The switch went off between the question and the write (or the hub refuses the value): `400` at `/handling`
    is `handling_invalid`, and a refused create still names its task_id."""
    wg = default_wg(on, account)
    refusal = (400, {"error": "request_invalid", "detail": {"pointers": ["/handling"]}})
    on.hooks[("POST", "/v1/tasks")] = lambda body, request: refusal
    created = tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "orchestrator")[1]
    assert (created["error"], created["reason"], created["hub_error"], created["status"]) == (
        "invalid_argument",
        "handling_invalid",
        "request_invalid",
        400,
    )
    assert "task_id" in created
    captured = tool.run("task", "capture", "--wg", wg, "--title", "Later", "--handling", "todo")[1]
    assert (captured["reason"], captured["hub_error"]) == ("handling_invalid", "request_invalid")
    # another pointer, another status or no list: unchanged
    for answer in (
        (400, {"error": "request_invalid", "detail": {"pointers": ["/title"]}}),
        (400, {"error": "request_invalid", "detail": {"pointers": "/handling"}}),
        (409, {"error": "conflict", "detail": {"pointers": ["/handling"]}}),
    ):
        on.hooks[("POST", "/v1/tasks")] = _answering(answer)
        other = tool.run("task", "capture", "--wg", wg, "--title", "Later", "--handling", "todo")[1]
        assert (other["error"], "reason" in other) == ("hub_refused", False), answer


def test_task_capture_takes_only_todo(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    code, captured = tool.run("task", "capture", "--wg", wg, "--title", "Later", "--handling", "todo")
    assert code == 0, captured
    assert captured["handling"] == "todo"
    assert _bodies(on, "POST", "/v1/tasks")[-1]["handling"] == "todo"
    assert _row(on, captured["task_id"])["handling"] == "todo"
    seen = len(on.requests)
    for value in ("session", "orchestrator"):
        refused = tool.run("task", "capture", "--wg", wg, "--title", "Later", "--handling", value)[1]
        assert (refused["reason"], refused["allowed"]) == ("handling_invalid", ["todo"])
    assert _written(on, seen) == []
    assert ("GET", "/v1/config") not in _since(on, seen)
    # without the option nothing is sent: the hub stores a captured task as todo
    plain = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]
    assert "handling" not in plain
    assert "handling" not in _bodies(on, "POST", "/v1/tasks")[-1]
    assert _row(on, plain["task_id"])["handling"] == "todo"


def test_task_start_changes_the_handling_before_the_first_prompt(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    task = tool.run("task", "capture", "--wg", wg, "--title", "Look at topic xy")[1]["task_id"]
    refused = tool.run("task", "start", "--task", task, "--handling", "todo")[1]
    assert (refused["reason"], refused["allowed"]) == ("handling_invalid", ["session", "orchestrator"])
    # a blank prompt is refused before the handling is changed
    assert tool.run("task", "start", "--task", task, "--text", " ", "--handling", "orchestrator")[1]["error"] == (
        "invalid_argument"
    )
    assert handling_state(on).changes == []
    code, started = tool.run("task", "start", "--task", task, "--handling", "orchestrator", "--model", FABLE)
    assert code == 0, started
    assert (started["handling"], started["model_id"], started["status"]) == ("orchestrator", FABLE, "inProgress")
    wanted = {
        ("PUT", f"/v1/tasks/{task}/handling"): "handling",
        ("PUT", f"/v1/tasks/{task}/model"): "model",
        ("POST", f"/v1/tasks/{task}/prompts"): "prompt",
    }
    assert [wanted[(r.method, r.path)] for r in on.requests if (r.method, r.path) in wanted] == [
        "handling",
        "model",
        "prompt",
    ]
    assert _row(on, task)["handling"] == "orchestrator"
    # without --handling nothing is sent: the hub starts a to-do as session
    other = tool.run("task", "capture", "--wg", wg, "--title", "Another one")[1]["task_id"]
    plain = tool.run("task", "start", "--task", other)[1]
    assert "handling" not in plain
    assert _bodies(on, "PUT", f"/v1/tasks/{other}/handling") == []
    assert _row(on, other)["handling"] == "session"


@pytest.mark.parametrize("features", [{"work_management": True, "task_handling": True}, {"work_management": True}])
def test_without_handling_nothing_is_sent_or_read(tool: Tool, hub: HubFake, account: User, features: Any) -> None:
    """The hub applies the organization's preselection and role model itself, so without `--handling` the tool sends
    no handling and reads neither the organization's setting nor the switch, whether it is on or off; a handling
    chosen before a start stays. (`task create` is given `--no-coordinator`, so it does not read the setting for the
    default working modes either, `test_coordinator_default.py`.)"""
    org = private_org(hub, account)
    wg = default_wg(hub, account)
    hub.features = {"work_management": True, "task_handling": True}
    assert tool.run("org", "task-handling", "--set", "default_handling=orchestrator")[0] == 0
    chosen = tool.run("task", "capture", "--wg", wg, "--title", "Chosen")[1]["task_id"]
    assert tool.run("task", "handling", "--task", chosen, "--handling", "session")[0] == 0
    hub.features = features
    seen, sent = len(hub.requests), len(_bodies(hub, "POST", "/v1/tasks"))
    created = tool.run("task", "create", "--wg", wg, "--text", "Do it", "--no-coordinator")[1]
    todo = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]
    started = tool.run("task", "start", "--task", todo["task_id"])[1]
    kept = tool.run("task", "start", "--task", chosen)[1]
    assert [("handling" in answer) for answer in (created, todo, started, kept)] == [False] * 4
    assert all("handling" not in body for body in _bodies(hub, "POST", "/v1/tasks")[sent:])
    asked = _since(hub, seen)
    assert ("GET", f"/v1/orgs/{org}/task-handling") not in asked
    assert ("GET", "/v1/config") not in asked
    assert [path for method, path in asked if method == "PUT" and path.endswith("/handling")] == []
    # the hub's own choice: the preselection for a task with its prompt (while on), todo for a captured one, session
    # for a started to-do; a handling chosen before stays
    on = "task_handling" in features
    assert _row(hub, created["task_id"])["handling"] == ("orchestrator" if on else "session")
    assert (_row(hub, todo["task_id"])["handling"], _row(hub, chosen)["handling"]) == ("session", "session")


def test_task_start_is_not_started_when_the_hub_refuses_the_handling(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    task = tool.run("task", "capture", "--wg", wg, "--title", "Look at topic xy")[1]["task_id"]
    handling_state(on).running.add(task)
    refused = tool.run("task", "start", "--task", task, "--handling", "orchestrator")[1]
    assert (refused["error"], refused["reason"], refused["hub_error"], refused["status"]) == (
        "hub_refused",
        "handling_running",
        "conflict",
        409,
    )
    assert not _bodies(on, "POST", f"/v1/tasks/{task}/prompts")
    assert _row(on, task)["status"] == "todo"


# --- task handling ---


def test_task_handling_changes_it(tool: Tool, on: HubFake, account: User) -> None:
    wg = default_wg(on, account)
    task = tool.run("task", "capture", "--wg", wg, "--title", "Later", "--handling", "todo")[1]["task_id"]
    code, changed = tool.run("task", "handling", "--task", task, "--handling", "orchestrator")
    assert code == 0, changed
    url = f"{on.origin}/o/{private_org(on, account)}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    assert changed == {"ok": True, "task_id": task, "url": url, "handling": "orchestrator"}
    assert _bodies(on, "PUT", f"/v1/tasks/{task}/handling")[-1] == {"handling": "orchestrator"}
    assert tool.run("task", "handling", "--task", task, "--handling", "todo")[1]["handling"] == "todo"
    assert handling_state(on).changes == [(task, "orchestrator"), (task, "todo")]
    # the form here: an unknown value is the parser's, a malformed task the tool's, before the switch is asked
    seen = len(on.requests)
    assert tool.run("task", "handling", "--task", task, "--handling", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "handling", "--task", "x", "--handling", "todo")[1]["error"] == "invalid_argument"
    assert _written(on, seen) == []
    assert ("GET", "/v1/config") not in _since(on, seen)


def test_task_handling_shows_every_refusal_of_the_hub(tool: Tool, on: HubFake, account: User, tmp_path: Path) -> None:
    wg = default_wg(on, account)
    task = new_task(tool, wg)
    # unknown: 404
    unknown = tool.run("task", "handling", "--task", uuid7(), "--handling", "session")[1]
    assert (unknown["error"], unknown["hub_error"], "reason" in unknown) == ("hub_refused", "not_found", False)
    # a main session that has not ended: running (a session row that runs, or the fake's set)
    session = uuid7()
    _row(on, task)["main_session_id"] = session
    on.tasks[task]["sessions"] = [{"session": {"session_id": session, "state": "working"}}]
    running = tool.run("task", "handling", "--task", task, "--handling", "orchestrator")[1]
    assert (running["reason"], running["hub_error"], running["status"]) == ("handling_running", "conflict", 409)
    assert running["next"].startswith("A main session of the task is still running")
    on.tasks[task]["sessions"] = [{"session": {"session_id": session, "state": "stopped"}}]
    assert tool.run("task", "handling", "--task", task, "--handling", "orchestrator")[1]["handling"] == "orchestrator"
    # the hub's 400 at /handling: handling_invalid
    path = ("PUT", f"/v1/tasks/{task}/handling")
    on.hooks[path] = _answering((400, {"error": "request_invalid", "detail": {"pointers": ["/handling"]}}))
    invalid = tool.run("task", "handling", "--task", task, "--handling", "todo")[1]
    assert (invalid["error"], invalid["reason"], invalid["hub_error"]) == (
        "invalid_argument",
        "handling_invalid",
        "request_invalid",
    )
    del on.hooks[path]
    # closed: refused, while the unchanged value is answered as it is
    _row(on, task)["state"] = "closed"
    closed = tool.run("task", "handling", "--task", task, "--handling", "session")[1]
    assert (closed["reason"], closed["status"]) == ("handling_closed", 409)
    assert closed["next"].startswith("The task is closed")
    assert tool.run("task", "handling", "--task", task, "--handling", "orchestrator")[1]["handling"] == "orchestrator"
    # the hosted orchestrator's task and an analysis: always session
    _row(on, task)["state"] = "idle"
    _row(on, task)["handling"] = "session"
    _row(on, task)["orchestrator"] = True
    fixed = tool.run("task", "handling", "--task", task, "--handling", "orchestrator")[1]
    assert (fixed["reason"], fixed["fixed_for"], fixed["hub_error"], fixed["status"]) == (
        "handling_fixed",
        "orchestrator",
        "forbidden",
        403,
    )
    assert tool.run("task", "handling", "--task", task, "--handling", "session")[1]["handling"] == "session"
    _row(on, task)["orchestrator"] = False
    _row(on, task)["analysis"] = {"since": "x"}
    assert tool.run("task", "handling", "--task", task, "--handling", "todo")[1]["fixed_for"] == "analysis"
    # a reader of the workgroup: the hub's plain 403 stays what it is
    _row(on, task)["analysis"] = None
    other, _bob, _team, team_wg = reader(tool, on, tmp_path)
    theirs = new_task(tool, team_wg)
    forbidden = other.run("task", "handling", "--task", theirs, "--handling", "orchestrator")[1]
    assert (forbidden["error"], forbidden["hub_error"], "reason" in forbidden) == ("hub_refused", "forbidden", False)
    # a conflict for another reason stays as well
    on.hooks[("PUT", f"/v1/tasks/{task}/handling")] = lambda body, request: (
        409,
        {"error": "conflict", "detail": {"reason": "other"}},
    )
    assert "reason" not in tool.run("task", "handling", "--task", task, "--handling", "session")[1]


def test_a_started_task_never_becomes_a_to_do_again(tool: Tool, on: HubFake, account: User) -> None:
    """The hub refuses `todo` for a task that already had a main session (`409 conflict` `started`): shown as
    `handling_started` with its next step, and nothing changes; another handling stays allowed."""
    wg = default_wg(on, account)
    for task in (new_task(tool, wg), tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]["task_id"]):
        if _row(on, task)["handling"] == "todo":
            assert tool.run("task", "start", "--task", task)[0] == 0
        code, refused = tool.run("task", "handling", "--task", task, "--handling", "todo")
        assert code == 1
        assert (refused["error"], refused["reason"], refused["hub_error"], refused["status"]) == (
            "hub_refused",
            "handling_started",
            "conflict",
            409,
        )
        assert refused["next"] == NEXT_FOR_REASON[("hub_refused", "handling_started")]
        assert refused["next"].startswith("The task's agent has already started")
        assert _row(on, task)["handling"] == "session"
        assert tool.run("task", "handling", "--task", task, "--handling", "orchestrator")[1]["handling"] == (
            "orchestrator"
        )
    # a main session the row names counts as well
    task = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]["task_id"]
    _row(on, task)["handling"] = "session"
    _row(on, task)["main_session_id"] = uuid7()
    assert tool.run("task", "handling", "--task", task, "--handling", "todo")[1]["reason"] == "handling_started"
    assert handling_state(on).changes[-1] != (task, "todo")


@pytest.mark.parametrize("answer", [{}, {"task": "x"}, {"task": {"handling": "many"}}, {"task": {}}])
def test_task_handling_refuses_an_answer_without_a_handling(
    tool: Tool, on: HubFake, account: User, answer: dict[str, Any]
) -> None:
    task = new_task(tool, default_wg(on, account))
    on.hooks[("PUT", f"/v1/tasks/{task}/handling")] = lambda body, request: (200, answer)
    refused = tool.run("task", "handling", "--task", task, "--handling", "session")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid")


# --- task show, task list, task overview ---


def test_rows_name_the_handling_while_the_switch_is_on(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    wg = default_wg(on, account)
    coordinated = tool.run("task", "create", "--wg", wg, "--text", "x", "--handling", "orchestrator")[1]["task_id"]
    single = new_task(tool, wg)
    todo = tool.run("task", "capture", "--wg", wg, "--title", "Later")[1]["task_id"]
    wanted = {coordinated: "orchestrator", single: "session", todo: "todo"}
    assert tool.run("task", "show", "--task", coordinated)[1]["task"]["handling"] == "orchestrator"
    tool.forget_kept()
    seen = len(on.requests)
    listed = tool.run("task", "list", "--wg", wg)[1]["tasks"]
    assert {row["task_id"]: row["handling"] for row in listed} == wanted
    # the switch is asked once per listing, not per row
    assert _since(on, seen).count(("GET", "/v1/config")) == 1
    overview = tool.run("task", "list", "--org", org)[1]["tasks"]
    assert {row["task_id"]: row["handling"] for row in overview} == wanted
    # a row without a handling (a hub from before ADR-1012) or with an unknown one names none and asks nothing
    for row in (_row(on, task) for task in wanted):
        row.pop("handling")
    _row(on, single)["handling"] = "many"
    seen = len(on.requests)
    assert all("handling" not in row for row in tool.run("task", "list", "--wg", wg)[1]["tasks"])
    assert "handling" not in tool.run("task", "show", "--task", single)[1]["task"]
    assert ("GET", "/v1/config") not in _since(on, seen)


# --- org task-handling ---


def _line(name: str, value: str, default: str) -> str:
    return f"{name}: {value} (default {default}) - {handling.APPLIES[name]}"


def test_org_task_handling_prints_the_setting(tool: Tool, on: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(on, account)
    code, shown = tool.run("org", "task-handling")
    assert code == 0, shown
    assert shown["org_id"] == org
    assert (shown["settings"], shown["defaults"], shown["stored"], shown["set_at"]) == (DEFAULTS, DEFAULTS, False, None)
    assert [row["text"] for row in shown["values"]] == [
        _line("orchestrator_model", FABLE, FABLE),
        _line("executor_model", OPUS, OPUS),
        _line("session_model", OPUS, OPUS),
        _line("default_handling", "session", "session"),
        _line("default_modes", "none", "none"),
    ]
    assert shown["values"][0] == {
        "name": "orchestrator_model",
        "value": FABLE,
        "default": FABLE,
        "applies": handling.APPLIES["orchestrator_model"],
        "text": _line("orchestrator_model", FABLE, FABLE),
    }
    # the executor model is every subagent's of an orchestrator task at any depth, not only the orchestrator's child's
    assert shown["values"][1]["applies"] == (
        "the model a subagent of a task handled by an orchestrator session prefers when its request names no model,"
        " at any depth; a subagent below one that named its own model follows that one, unless a person chose the"
        " task's model, which it then runs on; only where the task's agent runs this model"
    )
    # members only; a malformed org; several organizations need --org
    assert tool.run("org", "task-handling", "--org", uuid7())[1]["hub_error"] == "not_found"
    assert tool.run("org", "task-handling", "--org", "x")[1]["error"] == "invalid_argument"
    other, _bob, team, _wg = reader(tool, on, tmp_path)
    ambiguous = tool.run("org", "task-handling")[1]
    assert (ambiguous["reason"], set(ambiguous["orgs"])) == ("org_ambiguous", {org, team})
    assert other.run("org", "task-handling", "--org", team)[1]["stored"] is False


def test_the_model_help_and_the_guide_name_the_role_model() -> None:
    """Without a chosen model a task prefers the organization's role model of its handling while task handling is on
    (ADR-1012 section 4), not only the model of the user's settings: the `--model` help and the guide say so."""
    commands = dict(lookup.walk(build_parser()))
    for command in ("task create", "task start"):
        (model,) = [action for action in commands[command]._actions if "--model" in action.option_strings]
        assert model.help is not None
        assert "the organization's role model of the task's handling while task handling is on" in model.help, command
        assert "else the model of your settings" in model.help, command
    guide = (Path(__file__).parents[3] / "src" / "agent_platform" / "guide.md").read_text(encoding="utf-8")
    assert "every task runs on the model of your user's settings unless one is chosen for it" not in guide
    assert "it\nprefers the organization's role model of its handling" in guide
    assert "subagent of a task handled by an orchestrator session prefers when its request names no model" in guide
    assert "An\norchestrator session runs on Claude and on OpenAI alike" in guide


def test_org_task_handling_set_sends_all_four(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    code, saved = tool.run(
        "org", "task-handling", "--org", org, "--set", f"executor_model={SONNET}", "--set", "default_handling=todo"
    )
    assert code == 0, saved
    assert _bodies(on, "PUT", f"/v1/orgs/{org}/task-handling")[-1] == {
        **DEFAULTS,
        "executor_model": SONNET,
        "default_handling": "todo",
    }
    assert (saved["stored"], saved["changed"]) == (True, ["default_handling", "executor_model"])
    assert saved["settings"] == {**DEFAULTS, "executor_model": SONNET, "default_handling": "todo"}
    assert isinstance(saved["set_at"], str)
    # the unchanged ones come from the current setting; an unchanged value changes nothing
    again = tool.run("org", "task-handling", "--set", f"session_model={SONNET}", "--set", f"executor_model={SONNET}")[1]
    assert again["changed"] == ["session_model"]
    assert _bodies(on, "PUT", f"/v1/orgs/{org}/task-handling")[-1] == {
        **DEFAULTS,
        "executor_model": SONNET,
        "session_model": SONNET,
        "default_handling": "todo",
    }
    shown = tool.run("org", "task-handling")[1]
    assert shown["values"][1]["text"] == _line("executor_model", SONNET, OPUS)
    # a to-do as the organization's default: a task with its prompt is handled by one session
    task = new_task(tool, default_wg(on, account))
    assert _row(on, task)["handling"] == "session"


def test_the_default_modes_are_set_and_taken_back(tool: Tool, on: HubFake, account: User) -> None:
    """ADR-1417 addendum "The default is a setting": an admin's `--set default_modes=coordinator`, and `none` back."""
    org = private_org(on, account)
    path = f"/v1/orgs/{org}/task-handling"
    code, saved = tool.run("org", "task-handling", "--set", "default_modes=coordinator")
    assert code == 0, saved
    assert _bodies(on, "PUT", path)[-1] == {**DEFAULTS, "default_modes": ["coordinator"]}
    assert (saved["changed"], saved["settings"]["default_modes"]) == (["default_modes"], ["coordinator"])
    assert saved["values"][-1]["text"] == _line("default_modes", "coordinator", "none")
    # another value keeps it, `none` empties it
    kept = tool.run("org", "task-handling", "--set", "default_handling=orchestrator")[1]
    assert kept["settings"]["default_modes"] == ["coordinator"]
    emptied = tool.run("org", "task-handling", "--set", "default_modes=none")[1]
    assert (emptied["changed"], emptied["settings"]["default_modes"]) == (["default_modes"], [])


def test_a_hub_from_before_the_default_modes_is_neither_shown_nor_sent_them(
    tool: Tool, on: HubFake, account: User
) -> None:
    org = private_org(on, account)
    path = f"/v1/orgs/{org}/task-handling"
    before = {name: value for name, value in DEFAULTS.items() if name != "default_modes"}
    answer = {"settings": before, "defaults": before, "stored": False, "set_at": None}
    on.hooks[("GET", path)] = on.hooks[("PUT", path)] = _answering((200, answer))
    shown = tool.run("org", "task-handling")[1]
    assert shown["settings"] == before
    assert [row["name"] for row in shown["values"]] == list(before)
    assert tool.run("org", "task-handling", "--set", f"session_model={SONNET}")[0] == 0
    assert _bodies(on, "PUT", path)[-1] == {**before, "session_model": SONNET}
    # named by the person it is sent, and the hub decides
    assert tool.run("org", "task-handling", "--set", "default_modes=coordinator")[1]["changed"] == ["default_modes"]
    assert _bodies(on, "PUT", path)[-1] == {**before, "default_modes": ["coordinator"]}


def test_org_task_handling_set_checks_the_form_first(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    seen = len(on.requests)
    for pair, reason in (
        ("session_model", "setting_invalid"),
        ("model=x", "setting_invalid"),
        ("session_model=/x", "model_invalid"),
        ("session_model=", "model_invalid"),
        ("default_handling=many", "handling_invalid"),
        ("default_modes=a38", "setting_invalid"),
        ("default_modes=", "setting_invalid"),
    ):
        refused = tool.run("org", "task-handling", "--org", org, "--set", pair)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", reason), pair
    twice = tool.run("org", "task-handling", "--set", f"session_model={OPUS}", "--set", f"session_model={SONNET}")[1]
    assert twice["reason"] == "setting_invalid"
    assert twice["next"].startswith("`--set` takes NAME=VALUE")
    assert _written(on, seen) == []
    assert ("GET", "/v1/config") not in _since(on, seen)


def test_org_task_handling_set_shows_the_hubs_refusals(tool: Tool, on: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(on, account)
    # a model the catalog does not allow: model_unknown naming the field
    unknown = tool.run("org", "task-handling", "--set", "orchestrator_model=claude-opus-1")[1]
    assert (unknown["error"], unknown["reason"], unknown["field"], unknown["hub_error"]) == (
        "invalid_argument",
        "model_unknown",
        "orchestrator_model",
        "params_invalid",
    )
    assert "agent-platform models --org <org_id>" in unknown["next"]
    # a member who is no admin
    other, _bob, team, _wg = reader(tool, on, tmp_path)
    refused = other.run("org", "task-handling", "--org", team, "--set", f"session_model={SONNET}")[1]
    assert (refused["error"], refused["hub_error"], refused["status"]) == ("not_admin", "forbidden", 403)
    # the hub's 400 at /default_handling, and refusals the tool shows as they are
    path = ("PUT", f"/v1/orgs/{org}/task-handling")
    for answer, shown in (
        ((400, {"error": "request_invalid", "detail": {"pointers": ["/default_handling"]}}), "handling_invalid"),
        ((400, {"error": "params_invalid", "detail": {"pointers": ["/default_handling"]}}), "handling_invalid"),
        ((400, {"error": "request_invalid", "detail": {"pointers": ["/session_model"]}}), None),
        ((400, {"error": "params_invalid", "detail": {"pointers": "/session_model"}}), None),
        ((409, {"error": "conflict", "detail": {"pointers": ["/default_handling"]}}), None),
    ):
        on.hooks[path] = _answering(answer)
        found = tool.run("org", "task-handling", "--org", org, "--set", "default_handling=orchestrator")[1]
        assert found.get("reason") == shown, answer
    del on.hooks[path]
    # with the PUT's pointers naming a model and something else: the model wins
    on.hooks[path] = lambda body, request: (
        400,
        {"error": "params_invalid", "detail": {"pointers": [5, "/executor_model"]}},
    )
    assert tool.run("org", "task-handling", "--org", org, "--set", f"executor_model={OPUS}")[1]["field"] == (
        "executor_model"
    )


@pytest.mark.parametrize(
    "answer",
    [
        {"settings": None, "defaults": DEFAULTS, "stored": False, "set_at": None},
        {"settings": DEFAULTS, "defaults": "x", "stored": False, "set_at": None},
        {"settings": {**DEFAULTS, "executor_model": "bad id"}, "defaults": DEFAULTS, "stored": False, "set_at": None},
        {"settings": {**DEFAULTS, "default_handling": "many"}, "defaults": DEFAULTS, "stored": False, "set_at": None},
        {
            "settings": {**DEFAULTS, "default_modes": "coordinator"},
            "defaults": DEFAULTS,
            "stored": False,
            "set_at": None,
        },
        {"settings": {**DEFAULTS, "default_modes": [1]}, "defaults": DEFAULTS, "stored": False, "set_at": None},
        {"settings": DEFAULTS, "defaults": DEFAULTS, "stored": "no", "set_at": None},
        {"settings": DEFAULTS, "defaults": DEFAULTS, "stored": True, "set_at": 5},
    ],
)
def test_org_task_handling_refuses_an_answer_without_its_form(
    tool: Tool, on: HubFake, account: User, answer: dict[str, Any]
) -> None:
    org = private_org(on, account)
    on.hooks[("GET", f"/v1/orgs/{org}/task-handling")] = lambda body, request: (200, answer)
    refused = tool.run("org", "task-handling")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid")


def test_shown_asks_the_switch_once() -> None:
    """A command that reads without the account's cache of reads still asks the hub once for all its rows."""

    class Counting:
        calls = 0

        def call(self, method: str, path: str) -> dict[str, Any]:
            self.calls += 1
            return {"features": {"task_handling": True}}

    account = Counting()
    shown = handling.Shown(account)  # type: ignore[arg-type]
    rows = [{"handling": "todo"}, {"handling": "session"}, {}, {"handling": "orchestrator"}]
    assert [shown.of(row) for row in rows] == [
        {"handling": "todo"},
        {"handling": "session"},
        {},
        {"handling": "orchestrator"},
    ]
    assert account.calls == 1


def test_refusal_and_checked_directly() -> None:
    error = PlatformError("hub_refused", hub_error="request_invalid", status=400)
    error.detail = {"pointers": ["/handling"]}
    mapped = handling.refusal(error)
    assert (mapped.code, mapped.fields["reason"], mapped.detail) == (
        "invalid_argument",
        "handling_invalid",
        error.detail,
    )
    other = PlatformError("no_device")
    assert handling.refusal(other) is other
    assert handling.checked("todo", handling.VALUES) == "todo"
    with pytest.raises(PlatformError) as refused:
        handling.checked("todo", handling.STARTED)
    assert refused.value.fields == {"reason": "handling_invalid", "allowed": ["session", "orchestrator"]}
    assert handling.chosen(None, None, handling.STARTED) is None  # type: ignore[arg-type] # nothing is asked
