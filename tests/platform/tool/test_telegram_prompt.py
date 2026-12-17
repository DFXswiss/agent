"""`telegram-prompt --session` (ADR-320, 05-runner.md section 17): the hosted orchestrator's agent tool turns a Telegram
text of its user into a prompt of its own task, sealed and signed here with `"channel": "telegram"`, through the relay.

The guest's `orch.sock` and the runner are played by `test_session.RelayFake` (each relay line forwarded to the hub
double unchanged); the hub double answers `GET /v1/me/orchestrator` as the hub does (`agent_hub.agents.hosted.view`).
Also pinned here: the command adds no permission - the session's agent cannot run it (MCP `run`, session mode), and
`relay.SESSION_ALLOWED` is exactly as before, the guest's withheld tools of the profile `orchestrator` are those of
ADR-912 (read-only lookups, nothing for Telegram), and the hub's and the runner's orchestration writes gain only the
upload of a prompt's attachments (ADR-908, the owner's decision of D-835-2: a Telegram picture or file;
`test_telegram_files`)."""

from __future__ import annotations

import argparse
import io
import json
import logging
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_guest import profiles
from agent_hub.agents import scope as hub_scope
from agent_platform import connector, relay, tasks, telegrambot, telegramprompt
from agent_platform.commands import Context
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.orchestrator import scope

from .conftest import Tool, make_tool
from .hubfake import HubFake, User
from .test_session import SESSION, RelayFake, approve, start
from .test_tasks import default_wg

TEXT = "Please look at the failing build, the secret word is zebra-quartz."
SECRET = "zebra-quartz"
OTHER = "0193000a-0000-7000-8000-0000000000ff"
PROMPT_ID = "0193000a-0000-7000-8000-0000000000a1"
"""The event ID the runner derived from the Telegram update (`telegram.inbound.prompt_id`)."""
REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def vm_relay(hub: HubFake) -> Iterator[RelayFake]:
    path = Path(tempfile.mkdtemp(prefix="ttel", dir="/tmp"))
    fake = RelayFake(str(path / "orch.sock"), hub)
    try:
        yield fake
    finally:
        fake.close()
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def placed(tool: Tool, hub: HubFake, account: User) -> dict[str, str]:
    """The hosted orchestrator's task, created by the user's computer: `{task, wg}`."""
    wg = default_wg(hub, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Orchestrate my work")
    assert code == 0, created
    return {"task": created["task_id"], "wg": wg}


@pytest.fixture
def orch(tmp_path: Path, hub: HubFake, account: User, vm_relay: RelayFake, placed: dict[str, str]) -> Tool:
    """The tool in the session VM, paired as the session's orchestrator of the user, and the hub naming that session
    and the task as the user's hosted orchestrator."""
    found = make_tool(tmp_path / "vm")
    found.env[relay.RELAY_ENV] = vm_relay.path
    started = start(found, hub)
    code, done = found.run("pair", "--session", "--handover", stdin=approve(hub, account, started))
    assert code == 0, done
    answer(hub, view(placed["task"], SESSION))
    return found


def view(task: str | None, session: str | None, phase: str = "running") -> dict[str, Any]:
    """`GET /v1/me/orchestrator` as `agent_hub.agents.hosted.view` answers it (`me-orchestrator-get.response.json`):
    the newest hosted orchestrator and the list of them, newest first."""
    if task is None:
        return {"orchestrator": None, "orchestrators": []}
    found = {
        "task_id": task,
        "number": 1,
        "org_id": OTHER,
        "wg_id": OTHER,
        "task_state": "open",
        "created_at": "2026-12-07T10:00:00.000Z",
        "session": None if session is None else {"session_id": session, "state": "idle", "device_id": None},
        "agent": None,
        "status": {
            "phase": phase,
            "step": None,
            "since": "2026-12-07T10:00:00.000Z",
            "reason": None,
            "until": None,
            "resumable": phase in {"ended", "paused"},
            "prompt_waiting": False,
        },
    }
    return {"orchestrator": found, "orchestrators": [found]}


def answer(hub: HubFake, body: object) -> None:
    hub.routes[:] = [route for route in hub.routes if route[1] != r"/v1/me/orchestrator"]
    hub.add_route("GET", r"/v1/me/orchestrator", lambda request, _body: (200, body))


def stdin(task: str, session: str = SESSION, text: str = TEXT, prompt_id: str | None = PROMPT_ID, **change: Any) -> str:
    given: dict[str, Any] = {"session_id": session, "task_id": task, "text": text, **change}
    if prompt_id is not None:
        given["prompt_id"] = prompt_id
    return json.dumps(given)


def conflicting(hub: HubFake, wg: str) -> Any:
    """The hub's rule for a given event ID (`agent_hub` refuses a second, different event with a stored ID as
    `409 event_conflict`): the hub double stores every other prompt as before."""

    def hook(body: Any, _request: object) -> tuple[int, dict[str, str]] | None:
        taken = {stored["event"]["header"]["id"] for stored in hub.events[wg]}
        if body["event"]["header"]["id"] in taken:
            return 409, {"error": "event_conflict"}
        return None

    return hook


def writes(hub: HubFake, since: int) -> list[tuple[str, str]]:
    return [(r.method, r.path) for r in hub.requests[since:] if r.method != "GET"]


# --- the command ----------------------------------------------------------------------------------------------------


def test_the_text_becomes_a_signed_prompt_of_the_orchestrators_task_with_the_channel(
    orch: Tool, tool: Tool, hub: HubFake, vm_relay: RelayFake, placed: dict[str, str]
) -> None:
    lines = len(vm_relay.lines)
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert code == 0, document
    stored = hub.events[placed["wg"]][-1]
    task_row = hub.tasks[placed["task"]]
    assert document == {
        "ok": True,
        "event_id": stored["event"]["header"]["id"],
        "scope_seq": stored["scope_seq"],
        "session_id": task_row["created"]["session"]["session_id"],
    }
    # the prompt event carries the ID the runner derived from the Telegram update
    assert document["event_id"] == stored["event"]["header"]["id"] == PROMPT_ID
    # the one write: the prompt of the orchestrator's own task, after the check at the hub
    assert writes(hub, since) == [("POST", f"/v1/tasks/{placed['task']}/prompts")]
    paths = [(r.method, r.path) for r in hub.requests[since:]]
    assert paths.index(("GET", "/v1/me/orchestrator")) < paths.index(("POST", f"/v1/tasks/{placed['task']}/prompts"))
    # every hub request went through the relay
    assert {line["op"] for line in vm_relay.lines[lines:]} == {"relay"}
    # opened and verified with the keys of the user's computer: a prompt with the channel, authored by the user
    code, shown = tool.run("task", "show", "--task", placed["task"])
    assert code == 0, shown
    assert shown["unverified"] == 0
    prompt = shown["events"][-1]
    owner = task_row["task"]["owner_id"]
    assert (prompt["id"], prompt["kind"], prompt["author"]) == (document["event_id"], "prompt", owner)
    assert prompt["body"] == {"attachments": [], "text": TEXT, "channel": "telegram"}
    # the text left the VM sealed only: not in the relay lines (what the guest journals), the hub's bodies or the answer
    relayed = json.dumps(vm_relay.lines)
    assert SECRET not in relayed
    assert b64u_encode(TEXT.encode()) not in relayed
    assert SECRET.encode() not in b"".join(hub.bodies)
    assert SECRET not in json.dumps(document)


def test_the_prompt_goes_running_only(orch: Tool, hub: HubFake, placed: dict[str, str]) -> None:
    """The write asks the hub never to start a main session or reopen the task (`running_only`, ADR-706)."""
    since = len(hub.bodies)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert code == 0, document
    sent = [json.loads(raw) for raw in hub.bodies[since:] if raw and b'"event"' in raw]
    assert [body.get("running_only") for body in sent] == [True]


@pytest.mark.parametrize("ended", ["MAIN_ENDED", "TASK_CLOSED"])
def test_a_main_session_that_ended_after_the_check_is_not_orchestrator(
    orch: Tool, hub: HubFake, placed: dict[str, str], ended: str
) -> None:
    """The hub names the session as running (step 2), but the main session ends or the task closes before the write:
    the hub refuses the write under the task's locks (`409 orchestrator_unavailable`, `not_running`) and stores
    nothing, and the command answers `not_orchestrator` - a Telegram text never restarts the orchestrator."""
    if ended == "MAIN_ENDED":
        hub.tasks[placed["task"]]["main_ended"] = True
    else:
        hub.tasks[placed["task"]]["task"]["state"] = "closed"
    events = len(hub.events[placed["wg"]])
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert (code, document["error"]) == (1, "not_orchestrator")
    assert len(hub.events[placed["wg"]]) == events


def test_another_refusal_of_the_hub_stays_what_it_is(orch: Tool, hub: HubFake, placed: dict[str, str]) -> None:
    """Only the reason `not_running` of `orchestrator_unavailable` is `not_orchestrator`."""
    hub.hooks[("POST", f"/v1/tasks/{placed['task']}/prompts")] = lambda _body, _request: (
        409,
        {"error": "orchestrator_unavailable", "detail": {"reason": "exists"}},
    )
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert (code, document["error"]) == (1, "hub_refused")


@pytest.mark.parametrize("found", ["NONE", "OTHER_TASK", "OTHER_SESSION", "NO_SESSION"])
def test_no_hosted_orchestrator_of_this_session_and_task_writes_nothing(
    orch: Tool, hub: HubFake, placed: dict[str, str], found: str
) -> None:
    """A well-formed answer that names no orchestrator, another task, another session or no session:
    `not_orchestrator`, nothing written."""
    bodies: dict[str, object] = {
        "NONE": view(None, None),
        "OTHER_TASK": view(OTHER, SESSION),
        "OTHER_SESSION": view(placed["task"], OTHER),
        "NO_SESSION": view(placed["task"], None),
    }
    answer(hub, bodies[found])
    events = len(hub.events[placed["wg"]])
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert (code, document["error"]) == (1, "not_orchestrator")
    assert writes(hub, since) == []
    assert len(hub.events[placed["wg"]]) == events


def _without(key: str) -> dict[str, Any]:
    found = view(TASK_PLACEHOLDER, SESSION)["orchestrator"]
    return {"orchestrator": {name: value for name, value in found.items() if name != key}}


TASK_PLACEHOLDER = "0190f0f0-0000-7000-8000-0000000000f1"
MALFORMED: dict[str, object] = {
    "NOT_AN_OBJECT": [],
    "NO_ORCHESTRATOR_KEY": {},
    "ORCHESTRATOR_NOT_OBJECT": {"orchestrator": "x"},
    "NO_TASK_ID": _without("task_id"),
    "NO_STATUS": _without("status"),
    "STATUS_NOT_OBJECT": {"orchestrator": {**_without("status")["orchestrator"], "status": "running"}},
    "PHASE_NOT_TEXT": {"orchestrator": {**_without("status")["orchestrator"], "status": {"phase": 1}}},
    "PHASE_NOT_IN_ENUM": {"orchestrator": {**_without("status")["orchestrator"], "status": {"phase": "odd"}}},
    "SESSION_NOT_OBJECT": {"orchestrator": {**_without("session")["orchestrator"], "session": "s"}},
    "SESSION_WITHOUT_ID": {"orchestrator": {**_without("session")["orchestrator"], "session": {"state": "idle"}}},
}


@pytest.mark.parametrize("found", sorted(MALFORMED))
def test_an_answer_of_another_shape_is_hub_refused_and_writes_nothing(
    orch: Tool, hub: HubFake, placed: dict[str, str], found: str
) -> None:
    """`GET /v1/me/orchestrator` of another shape is `hub_refused` (`response_invalid`), as `telegrambot.hub_state`
    answers one - never `not_orchestrator`, which would tell the chat that the orchestrator does not run."""
    answer(hub, MALFORMED[found])
    events = len(hub.events[placed["wg"]])
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert (code, document["error"], document["reason"]) == (1, "hub_refused", "response_invalid")
    assert writes(hub, since) == []
    assert len(hub.events[placed["wg"]]) == events


REFUSED_PHASES = ("ended", "stopping", "closed", "waiting", "starting")
"""The phases of `GET /v1/me/orchestrator` in which no main session of the orchestrator runs."""


def test_the_phases_split_the_contracts_phases() -> None:
    schema = json.loads((REPO_ROOT / "contracts" / "api" / "me-orchestrator-get.response.json").read_text())
    assert schema["properties"]["orchestrator"]["oneOf"][1] == {"$ref": "#/$defs/hosted"}
    found = schema["$defs"]["hosted"]["properties"]["status"]["properties"]["phase"]["enum"]
    assert set(telegrambot.LINK_PHASES) == {"running", "connecting", "paused"}
    assert set(telegrambot.LINK_PHASES) | set(REFUSED_PHASES) == set(found)
    assert set(telegrambot.LINK_PHASES).isdisjoint(REFUSED_PHASES)
    assert list(telegramprompt.PHASES) == found


def test_named_phase_refuses_a_phase_outside_the_contracts_enum() -> None:
    """A phase the contract does not name is an answer of another shape (`response_invalid`), not `not_orchestrator`."""
    with pytest.raises(PlatformError) as refused:
        telegramprompt.named_phase(view(OTHER, SESSION, "odd"), SESSION, OTHER)
    assert (refused.value.code, refused.value.fields.get("reason")) == ("hub_refused", "response_invalid")


@pytest.mark.parametrize("phase", REFUSED_PHASES)
def test_an_orchestrator_that_does_not_run_gets_no_prompt(
    orch: Tool, hub: HubFake, vm_relay: RelayFake, placed: dict[str, str], phase: str
) -> None:
    """The hub names this task and session, but the orchestrator ended, stops, is closed or waits for a start: the
    prompt is never sent (it could start a new session), nothing is written and nothing is paired. A starting or
    waiting one is `orchestrator_starting` (the runner keeps the text), every other `not_orchestrator`."""
    answer(hub, view(placed["task"], SESSION, phase))
    events = len(hub.events[placed["wg"]])
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    expected = "orchestrator_starting" if phase in telegramprompt.STARTING_PHASES else "not_orchestrator"
    assert (code, document["error"]) == (1, expected)
    assert writes(hub, since) == []
    assert len(hub.events[placed["wg"]]) == events
    # only reads: the check at the hub, never the prompt
    assert {r.method for r in hub.requests[since:]} == {"GET"}
    assert ("GET", "/v1/me/orchestrator") in {(r.method, r.path) for r in hub.requests[since:]}
    assert {line["op"] for line in vm_relay.lines} == {"relay"}
    assert SECRET not in json.dumps(document)


@pytest.mark.parametrize("phase", ["running", "connecting", "paused"])
def test_a_running_connecting_or_paused_orchestrator_takes_the_prompt(phase: str) -> None:
    assert telegramprompt.named_phase(view(OTHER, SESSION, phase), SESSION, OTHER) in telegrambot.LINK_PHASES


def dropped(_body: object, _request: object) -> None:
    """The hub double closes the connection without an answer: a network error behind the relay."""
    raise ConnectionResetError("the test drops the connection")


def refused_by_relay(_message: dict[str, Any]) -> bytes:
    """The runner refuses the relayed request (`{"ok": false, "error": <code>}`)."""
    return (json.dumps({"id": 1, "ok": False, "error": "refused"}) + "\n").encode()


@pytest.mark.parametrize(
    "failure",
    ["check_500", "check_dropped", "prompt_500", "prompt_403", "prompt_409", "prompt_dropped", "relay_refused"],
)
def test_the_text_stays_out_of_every_failure(
    *,
    orch: Tool,
    hub: HubFake,
    vm_relay: RelayFake,
    placed: dict[str, str],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    """Every error path after the input check - the hub's refusals and 5xx, a dropped connection behind the relay, the
    runner's refusal of the relay: the command fails, names no text, writes nothing else and pairs nothing."""
    caplog.set_level(logging.DEBUG)
    prompts = ("POST", f"/v1/tasks/{placed['task']}/prompts")
    check = ("GET", "/v1/me/orchestrator")
    hooks: dict[str, tuple[tuple[str, str], Any]] = {
        "check_500": (check, lambda _body, _request: (500, {"error": "internal"})),
        "check_dropped": (check, dropped),
        "prompt_500": (prompts, lambda _body, _request: (500, {"error": "internal"})),
        "prompt_403": (prompts, lambda _body, _request: (403, {"error": "forbidden"})),
        "prompt_409": (prompts, lambda _body, _request: (409, {"error": "state_conflict"})),
        "prompt_dropped": (prompts, dropped),
    }
    if failure in hooks:
        route, hook = hooks[failure]
        hub.hooks[route] = hook
    else:
        vm_relay.answer = refused_by_relay
    events = len(hub.events[placed["wg"]])
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert code == 1, document
    assert document["error"] != "not_orchestrator"
    assert len(hub.events[placed["wg"]]) == events
    # no write but the refused prompt itself: no pairing, no claim, no session start
    assert set(writes(hub, since)) <= {prompts}
    if failure.startswith("check") or failure == "relay_refused":
        assert writes(hub, since) == []
    captured = capfd.readouterr()
    for text in (json.dumps(document), captured.out, captured.err, caplog.text, json.dumps(vm_relay.lines)):
        assert SECRET not in text
    assert SECRET.encode() not in b"".join(hub.bodies)
    assert [path for path in orch.root.rglob("*") if path.is_file() and SECRET.encode() in path.read_bytes()] == []


def test_a_prompt_id_that_was_sent_before_is_prompt_taken_and_nothing_is_sent_twice(
    orch: Tool, hub: HubFake, vm_relay: RelayFake, placed: dict[str, str]
) -> None:
    """A second device hands the same Telegram update over (after the bot moved to it): its tool seals another event
    with the same ID, the hub refuses it as `409 event_conflict`, and the prompt is not sent again."""
    prompts = ("POST", f"/v1/tasks/{placed['task']}/prompts")
    hub.hooks[prompts] = conflicting(hub, placed["wg"])
    code, first = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert code == 0, first
    assert first["event_id"] == PROMPT_ID
    events = list(hub.events[placed["wg"]])
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert (code, document["error"]) == (1, "prompt_taken")
    # one refused prompt, nothing else written, the first prompt stays the only one with that ID
    assert writes(hub, since) == [prompts]
    assert hub.events[placed["wg"]] == events
    assert [s["event"]["header"]["id"] for s in hub.events[placed["wg"]]].count(PROMPT_ID) == 1
    assert SECRET not in json.dumps(document)
    # another prompt ID of the same task is a new prompt
    other = "0193000a-0000-7000-8000-0000000000a2"
    code, again = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"], prompt_id=other))
    assert code == 0, again
    assert again["event_id"] == hub.events[placed["wg"]][-1]["event"]["header"]["id"] == other


@pytest.mark.parametrize(
    ("status", "error"), [(409, "id_conflict"), (403, "forbidden"), (404, "not_found"), (400, "signature_invalid")]
)
def test_another_refusal_of_the_prompt_stays_as_it_was(
    orch: Tool, hub: HubFake, placed: dict[str, str], status: int, error: str
) -> None:
    """Only the hub's `event_conflict` is `prompt_taken`; every other refusal keeps the tool's code and the hub's."""
    hub.hooks[("POST", f"/v1/tasks/{placed['task']}/prompts")] = lambda _body, _request: (status, {"error": error})
    code, document = orch.run("telegram-prompt", "--session", stdin=stdin(placed["task"]))
    assert code == 1, document
    assert document["error"] not in {"prompt_taken", "not_orchestrator"}
    assert document.get("hub_error") == error, document


def test_named_phase_needs_an_object_answer() -> None:
    with pytest.raises(PlatformError) as refused:
        telegramprompt.named_phase([], SESSION, OTHER)
    assert (refused.value.code, refused.value.fields.get("reason")) == ("hub_refused", "response_invalid")
    assert telegramprompt.named_phase(view(None, None), SESSION, OTHER) is None
    assert telegramprompt.named_phase(view(OTHER, SESSION), SESSION, OTHER) in telegrambot.LINK_PHASES


@pytest.mark.parametrize(
    "text",
    [
        "no json",
        "[]",
        json.dumps({"session_id": SESSION, "task_id": OTHER}),
        "BAD_SESSION",
        "BAD_TASK",
        "TEXT_NOT_STRING",
        "BLANK",
        "EMPTY",
        "TOO_LONG",
        "EXTRA",
        "NO_PROMPT_ID",
        "BAD_PROMPT_ID",
        "PROMPT_ID_V4",
        "PROMPT_ID_NOT_STRING",
    ],
)
def test_a_malformed_input_is_refused_before_the_hub_is_asked(
    orch: Tool, hub: HubFake, vm_relay: RelayFake, placed: dict[str, str], text: str
) -> None:
    task = placed["task"]
    changes: dict[str, str] = {
        "BAD_SESSION": stdin(task, session="not-a-uuid"),
        "BAD_TASK": stdin("x"),
        "TEXT_NOT_STRING": json.dumps({"session_id": SESSION, "task_id": task, "text": 5, "prompt_id": PROMPT_ID}),
        "NO_PROMPT_ID": stdin(task, prompt_id=None),
        "BAD_PROMPT_ID": stdin(task, prompt_id="not-a-uuid"),
        "PROMPT_ID_V4": stdin(task, prompt_id="0193000a-0000-4000-8000-0000000000a1"),
        "PROMPT_ID_NOT_STRING": json.dumps({"session_id": SESSION, "task_id": task, "text": TEXT, "prompt_id": 7}),
        "BLANK": stdin(task, text=" \n "),
        "EMPTY": stdin(task, text=""),
        "TOO_LONG": stdin(task, text="x" * (tasks.PROMPT_MAX + 1)),
        "EXTRA": stdin(task, chat_id=7),
    }
    lines = len(vm_relay.lines)
    since = len(hub.requests)
    code, document = orch.run("telegram-prompt", "--session", stdin=changes.get(text, text))
    assert (code, document["error"]) == (1, "invalid_argument")
    assert len(vm_relay.lines) == lines
    assert len(hub.requests) == since


def test_only_the_guests_exact_command_line_in_session_mode(orch: Tool, tool: Tool, placed: dict[str, str]) -> None:
    given = stdin(placed["task"])
    for argv in (["telegram-prompt"], ["telegram-prompt", "--session", "--x"], ["telegram-prompt", "-h", "--session"]):
        assert orch.run(*argv, stdin=given)[1]["error"] == "not_in_session", argv
    # outside session mode (a computer of the user) it does nothing: without the session's relay there is no way to the
    # hub (`hub_unreachable`, an unknown outcome for the runner, never `request_invalid`)
    assert tool.run("telegram-prompt", "--session", stdin=given)[1]["error"] == "hub_unreachable"
    assert tool.run("telegram-prompt", stdin=given)[1]["error"] == "invalid_argument"


def test_a_prompt_body_names_only_a_known_channel(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]["task_id"]
    opened = Context(tool.env, io.StringIO()).account(argparse.Namespace(platform_root_key=None))
    try:
        since = len(hub.requests)
        with pytest.raises(PlatformError) as refused:
            tasks.send_prompt(opened, task, "x", channel="sms")
        assert refused.value.code == "invalid_argument"
        assert len(hub.requests) == since
        event_id, sent = tasks.send_prompt(opened, task, "From the web")
    finally:
        opened.close()
    assert sent["task_id"] == task
    assert hub.events[wg][-1]["event"]["header"]["id"] == event_id
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["events"][-1]["body"] == {"attachments": [], "text": "From the web"}


# --- no added permission (acceptance 4) -----------------------------------------------------------------------------


def test_the_models_mcp_run_refuses_the_command(orch: Tool, tool: Tool, placed: dict[str, str]) -> None:
    given = stdin(placed["task"])
    for env in (orch.env, tool.env):
        for argv in (["telegram-prompt", "--session"], ["telegram-prompt"], ["telegram-prompt", "--session", "-h"]):
            document = connector.tool_run({"args": argv, "stdin": given}, env)
            assert document["error"] == "invalid_argument", (argv, document)
    assert ["telegram-prompt"] in connector.REFUSED


def test_the_command_is_the_guests_own_and_not_in_the_allow_list() -> None:
    assert relay.guest_command(["telegram-prompt", "--session"]) is True
    assert relay.refused_in_session(["telegram-prompt", "--session"]) is False
    # the guest's other commands stay as they were
    assert relay.guest_command(["pair", "--session"]) is True
    assert relay.guest_command(["mcp", "--socket", "/x"]) is True
    assert relay.guest_command(["task", "prompt"]) is False
    for argv in (["telegram-prompt"], ["telegram-prompt", "--session", "--handover"], ["telegram-prompt", "-x"]):
        assert relay.guest_command(argv) is False
        assert relay.refused_in_session(argv) is True


def test_session_allowed_is_unchanged() -> None:
    assert relay.SESSION_ALLOWED == (
        ("guide",),
        ("search",),
        ("status",),
        ("org", "list"),
        ("wg", "list"),
        ("task", "create"),
        ("task", "capture"),
        ("task", "start"),
        ("task", "prompt"),
        ("task", "queue"),
        ("task", "show"),
        ("task", "follow"),
        ("task", "wait"),
        ("task", "list"),
        ("task", "overview"),
        ("task", "close"),
        ("session", "show"),
        ("session", "stop"),
        ("session", "interrupt"),
        ("modes", "list"),
        ("task", "mode"),
        # added by ADR-940 section 7, not by the Telegram channel: a monitor's state and its pause and resume
        ("monitor", "list"),
        ("monitor", "show"),
        ("task", "pause"),
        ("task", "resume"),
        ("telegram", "ask"),  # ADR-993: builds a question block, calls nobody
        # added by ADR-1517 section 3, not by the Telegram channel: two reads of which task answers for a pull request
        ("pr", "show"),
        ("pr", "list"),
    )


ORCHESTRATION_WRITES = {
    ("POST", "/v1/tasks"),
    ("POST", "/v1/tasks/{task}/prompts"),
    ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"),
    ("POST", "/v1/tasks/{task}/close"),
    ("POST", "/v1/sessions/{session}/control"),
    ("PUT", "/v1/tasks/{task}/modes/{mode}"),
    ("DELETE", "/v1/tasks/{task}/modes/{mode}"),
    ("PUT", "/v1/tasks/{task}/monitor"),
}
"""The writes of the hosted orchestrator's agent as they were before the Telegram channel (ADR-320 section 3), plus
pausing and resuming a monitor (ADR-940 section 7), which the Telegram channel does not add either."""
ATTACHMENT_WRITES = {
    ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
    ("POST", "/v1/workgroups/{wg}/attachments/{object}/commit"),
}
"""The two writes ADR-908 adds (the owner's decision of D-835-2, option F1): the upload of a prompt's attachments, so a
Telegram picture or file reaches the orchestrator and goes on to the task it creates (`--attach`)."""


def test_the_hubs_rule_for_the_orchestrators_writes_adds_only_the_attachments() -> None:
    """Read only: the hub admits the same writes of the orchestrator's agent and, since ADR-908, the upload of a
    prompt's attachments; the Telegram routes add nothing else."""
    assert set(hub_scope.ORCHESTRATION_WRITES) == ORCHESTRATION_WRITES | ATTACHMENT_WRITES
    for method, route in (
        ("PUT", "/v1/me/credentials/{kind}"),
        ("DELETE", "/v1/me/credentials/{kind}"),
        ("PUT", "/v1/device/telegram/{owner}"),
        ("POST", "/v1/device-requests"),
    ):
        assert not hub_scope.orchestration_allowed(method, route, "browser"), (method, route)
    assert hub_scope.orchestration_allowed("GET", "/v1/me/telegram", "browser")


def test_the_runners_relay_rule_for_the_orchestrator_adds_only_the_attachments() -> None:
    assert set(scope.ORCHESTRATION_WRITES) == ORCHESTRATION_WRITES | ATTACHMENT_WRITES
    task = "0193000a-0000-7000-8000-00000000000e"
    assert scope.relay_allowed("orchestrator", "POST", f"/v1/tasks/{task}/prompts")
    assert scope.relay_allowed("orchestrator", "GET", "/v1/me/orchestrator")
    files = f"/v1/workgroups/{task}/attachments/{OTHER}"
    for index in ("0", "9", "31", "99"):
        assert scope.relay_allowed("orchestrator", "PUT", f"{files}/chunks/{index}"), index
    assert scope.relay_allowed("orchestrator", "POST", f"{files}/commit")
    for method, target in (
        ("PUT", "/v1/me/credentials/telegram_bot"),
        ("POST", "/v1/me/telegram"),
        ("POST", f"/v1/orgs/{task}/log"),
        ("POST", "/v1/events"),
        ("PUT", f"{files}/chunks/01"),  # not an index of the hub's form
        ("PUT", f"{files}/chunks/100"),
        ("PUT", f"{files}/commit"),
        ("POST", f"{files}/chunks/0"),
        ("DELETE", f"{files}"),
    ):
        assert not scope.relay_allowed("orchestrator", method, target), (method, target)


def test_the_guests_withheld_tools_of_the_orchestrator_are_those_of_adr_912() -> None:
    """The Telegram channel adds no tool: the orchestrator's tools are those of ADR-320 section 3 as amended by ADR-912
    (read-only lookups), nothing that sends to Telegram."""
    assert profiles.ORCHESTRATOR == "orchestrator"
    withheld = ("AskUserQuestion", "Edit", "NotebookEdit", "Write")
    assert withheld == profiles.ORCHESTRATOR_WITHHELD
    assert frozenset({"get_context", "get_notifications", "get_task", "get_task_messages", "list_tasks"}) == (
        profiles.ORCHESTRATOR_READS
    )
    assert frozenset({"get_operation", "list_operations", "request_operation"}) == profiles.ORCHESTRATOR_LOOKUPS
    assert frozenset({"analysis"}) == profiles.NO_WEB_SEARCH
    hidden = set(profiles.disallowed_tools({"name": "orchestrator", "operations": []}))
    kept = {f"mcp__platform__{tool}" for tool in profiles.ORCHESTRATOR_READS | profiles.ORCHESTRATOR_LOOKUPS}
    assert hidden.isdisjoint(kept)
    assert {"Write", "Edit", "mcp__platform__browser_navigate", "mcp__platform__workvm_exec"} <= hidden
