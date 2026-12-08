"""U-GST-orchestrator: a Telegram text for the claimed hosted orchestrator (``POST /v1/sessions/{id}/orchestrator/
telegram``, ``Orchestrator.telegram``): only the claimed orchestrator's running session gets it, the tool runs as the
account with the text and the prompt's ID on stdin, a refusal keeps the tool's code, and the text reaches no command
line, journal or log.

The agent tool itself, through a relay to a hub double, is ``tests/platform/tool/test_telegram_prompt.py``."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_guest import orchestrator
from agent_guest.control import ControlContext
from agent_guest.orchestrator import LinuxTool, Orchestrator, OrchestratorError, Record
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, ControlClient
from tests.platform.guest.orchestrator.conftest import KEYS, OTHER_ID, FakeTool, Reloads, add_session, set_state
from tests.platform.guest.orchestrator.test_orchestrator import Commands, claimed
from tests.platform.guest.orchestrator.test_routes import claim

TASK_ID = "0193000a-0000-7000-8000-00000000000e"
EVENT_ID = "0193000a-0000-7000-8000-00000000000d"
PROMPT_ID = "0193000a-0000-7000-8000-0000000000a1"
"""The event ID the runner derived from the Telegram update."""
TEXT = "Please look at the failing build, the secret word is zebra-quartz."
ANSWER = {"event_id": EVENT_ID, "scope_seq": 3, "session_id": SESSION_ID}
COMMAND = "telegram-prompt --session"
PATH = f"/v1/sessions/{SESSION_ID}/orchestrator/telegram"
BODY = {"text": TEXT, "prompt_id": PROMPT_ID}


@pytest.fixture
def ready(orch: Orchestrator, context: ControlContext, tool: FakeTool, session: Session) -> Orchestrator:
    """The claimed orchestrator of the idle session, whose task the guest knows; the tool answers as it does."""
    claimed(orch, context, session)
    orch.task = {SESSION_ID: TASK_ID}.get
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    return orch


def refused(call: Callable[[], object]) -> OrchestratorError:
    with pytest.raises(OrchestratorError) as error:
        call()
    return error.value


# -- Orchestrator.telegram -------------------------------------------------------------------------------------------


def test_the_claimed_running_orchestrator_signs_the_text_with_its_tool(
    ready: Orchestrator, context: ControlContext, tool: FakeTool
) -> None:
    for state in ("idle", "working"):
        set_state(context, state)
        assert ready.telegram(SESSION_ID, TEXT, PROMPT_ID) == ANSWER
        assert tool.calls[-1] == ("telegram-prompt", "--session")
        assert tool.inputs[-1] == {"session_id": SESSION_ID, "task_id": TASK_ID, "text": TEXT, "prompt_id": PROMPT_ID}
    assert tuple(orchestrator.TELEGRAM_COMMAND) == ("telegram-prompt", "--session")


def test_another_session_is_not_found_and_the_tool_never_runs(
    ready: Orchestrator, context: ControlContext, tool: FakeTool
) -> None:
    add_session(context)
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram(OTHER_ID, TEXT, PROMPT_ID)).code == "not_found"
    ready._save(None)  # no orchestrator in this VM at all
    assert refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID)).code == "not_found"
    assert len(tool.calls) == calls


@pytest.mark.parametrize("phase", ["keys", "handover", "failed"])
def test_an_orchestrator_that_is_not_claimed_is_a_state_conflict(
    ready: Orchestrator, tool: FakeTool, phase: str
) -> None:
    ready._save(Record(SESSION_ID, phase, KEYS, "x"))
    calls = len(tool.calls)
    error = refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID))
    assert (error.code, error.cause) == ("state_conflict", None)
    assert len(tool.calls) == calls


@pytest.mark.parametrize("state", ["suspended", "resuming", "stopping", "agent_starting"])
def test_a_session_that_does_not_run_is_a_state_conflict(
    ready: Orchestrator, context: ControlContext, tool: FakeTool, state: str
) -> None:
    """A paused hosted orchestrator: the runner resumes it first (the bridge), then hands the text over again."""
    set_state(context, state)
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID)).code == "state_conflict"
    assert len(tool.calls) == calls


def test_a_session_whose_task_the_guest_does_not_know_is_a_state_conflict(ready: Orchestrator, tool: FakeTool) -> None:
    ready.task = lambda session_id: None
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID)).code == "state_conflict"
    assert len(tool.calls) == calls


def test_the_default_task_comes_from_the_session_manager(
    context: ControlContext, tool: FakeTool, reloads: Reloads, session: Session
) -> None:
    created = Orchestrator(context, tool, spawn=lambda target: target(), reload=reloads, depth=lambda sid: 0)
    created._save(Record(SESSION_ID, "claimed", KEYS, "x"))
    set_state(context, "idle")
    # no manager meta for this session: its task is unknown
    assert refused(lambda: created.telegram(SESSION_ID, TEXT, PROMPT_ID)).code == "state_conflict"
    assert tool.calls == []


@pytest.mark.parametrize(
    ("code", "expected", "cause"),
    [
        ("not_orchestrator", "state_conflict", "not_orchestrator"),
        ("orchestrator_starting", "state_conflict", "orchestrator_starting"),
        ("invalid_argument", "request_invalid", "invalid_argument"),
        ("prompt_taken", "id_conflict", "prompt_taken"),
        ("hub_unreachable", "unavailable", "hub_unreachable"),
        ("hub_refused", "unavailable", "hub_refused"),
        ("tool_failed", "unavailable", "tool_failed"),
        ("Not A Code", "unavailable", "tool_failed"),
        ("x" * 65, "unavailable", "tool_failed"),
    ],
)
def test_a_refusal_of_the_tool_keeps_its_code_as_the_cause(
    ready: Orchestrator, tool: FakeTool, code: str, expected: str, cause: str
) -> None:
    tool.fail[COMMAND] = code
    error = refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID))
    assert (error.code, error.cause) == (expected, cause)
    assert tool.inputs[-1]["prompt_id"] == PROMPT_ID


def test_the_refusals_that_mean_no_prompt_was_sent() -> None:
    assert orchestrator.TELEGRAM_REFUSALS == {
        "not_orchestrator": "state_conflict",
        "orchestrator_starting": "state_conflict",
        "invalid_argument": "request_invalid",
        "prompt_taken": "id_conflict",
    }


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": True},
        {"ok": True, **ANSWER, "event_id": "x"},
        {"ok": True, **ANSWER, "scope_seq": 0},
        {"ok": True, **ANSWER, "session_id": None},
    ],
)
def test_an_answer_of_the_tool_outside_the_contract_is_unavailable(
    ready: Orchestrator, tool: FakeTool, answer: dict[str, object]
) -> None:
    tool.answers[COMMAND] = answer
    error = refused(lambda: ready.telegram(SESSION_ID, TEXT, PROMPT_ID))
    assert (error.code, error.cause) == ("unavailable", "tool_failed")


def test_the_tool_runs_outside_the_lock(ready: Orchestrator, tool: FakeTool) -> None:
    """Its hub requests go through ``relay``; another thread may take the lock meanwhile (an end, a relay)."""
    seen: list[bool] = []

    def other_thread() -> None:
        taken = ready._lock.acquire(timeout=1)
        if taken:
            ready._lock.release()
        seen.append(taken)

    def probe() -> None:
        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join(5)

    tool.on_claim = probe
    assert ready.telegram(SESSION_ID, TEXT, PROMPT_ID) == ANSWER
    assert seen == [True]


# -- the control route -------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("orch", "session")
def test_the_route_over_the_control_socket(
    control_client: ControlClient, context: ControlContext, tool: FakeTool, orch: Orchestrator
) -> None:
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (404, {"error": "not_found"})
    claim(control_client, context)
    orch.task = {SESSION_ID: TASK_ID}.get
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (200, ANSWER)
    # the route passes the prompt's ID through to the tool
    assert tool.inputs[-1] == {"session_id": SESSION_ID, "task_id": TASK_ID, "text": TEXT, "prompt_id": PROMPT_ID}
    tool.fail[COMMAND] = "not_orchestrator"
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (409, {"error": "state_conflict", "detail": {"cause": "not_orchestrator"}})
    tool.fail[COMMAND] = "prompt_taken"
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (409, {"error": "id_conflict", "detail": {"cause": "prompt_taken"}})
    tool.fail[COMMAND] = "hub_unreachable"
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (503, {"error": "unavailable", "detail": {"cause": "hub_unreachable"}})
    for body in (
        {},
        {"text": TEXT},
        {"prompt_id": PROMPT_ID},
        {"text": "", "prompt_id": PROMPT_ID},
        {"text": "x" * 65537, "prompt_id": PROMPT_ID},
        {**BODY, "chat_id": 1},
        {"text": 5, "prompt_id": PROMPT_ID},
        {"text": TEXT, "prompt_id": "not-a-uuid"},
        {"text": TEXT, "prompt_id": 7},
    ):
        assert control_client.request("POST", PATH, body).status == 400, body
    reply = control_client.request("POST", f"/v1/sessions/{OTHER_ID}/orchestrator/telegram", BODY)
    assert reply.status == 404
    assert len([call for call in tool.calls if call == ("telegram-prompt", "--session")]) == 4


@pytest.mark.usefixtures("orch", "session")
def test_the_text_reaches_no_journal_and_no_log(
    control_client: ControlClient,
    context: ControlContext,
    tool: FakeTool,
    orch: Orchestrator,
    capfd: pytest.CaptureFixture[str],
) -> None:
    claim(control_client, context)
    orch.task = {SESSION_ID: TASK_ID}.get
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    assert control_client.request("POST", PATH, BODY).status == 200
    tool.fail[COMMAND] = "internal"
    assert control_client.request("POST", PATH, BODY).status == 503
    with context.journal.transaction() as db:
        dumped = "\n".join(db.iterdump())
    captured = capfd.readouterr()
    for place in (dumped, captured.out, captured.err):
        assert "zebra-quartz" not in place


# -- the tool as the account agent-orch --------------------------------------------------------------------------------


def test_linux_tool_gives_the_text_on_stdin_only(tmp_path: Path) -> None:
    commands = Commands(stdout='{"ok": true, "event_id": "e", "scope_seq": 3, "session_id": "s"}\n')
    tool = LinuxTool(
        "/run/agent-guest/orch.sock", "/run/agent-orch/mcp.sock", state_dir=str(tmp_path), run_command=commands
    )
    given = {"session_id": SESSION_ID, "task_id": TASK_ID, "text": TEXT, "prompt_id": PROMPT_ID}
    assert tool.run(list(orchestrator.TELEGRAM_COMMAND), given)["scope_seq"] == 3
    argv, kwargs = commands.calls[0]
    assert argv[:3] == ["runuser", "-u", "agent-orch"]
    assert argv[-3:] == [orchestrator.TOOL, "telegram-prompt", "--session"]
    assert not any("zebra-quartz" in word or PROMPT_ID in word for word in argv)
    assert "zebra-quartz" in kwargs["input"]
    assert PROMPT_ID in kwargs["input"]
    assert kwargs["timeout"] == orchestrator.TOOL_TIMEOUT_SECONDS
