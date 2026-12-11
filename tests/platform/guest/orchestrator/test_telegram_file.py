"""U-GST-orchestrator: a Telegram picture or file for the claimed hosted orchestrator (ADR-908; ``POST
/v1/sessions/{id}/orchestrator/telegram/file``, ``Orchestrator.telegram_file``): only the claimed orchestrator's running
session gets it, the tool runs as the account with the file's bytes, name, type, caption and album on stdin (it makes
the prompt's text and attaches the file, ``tests/platform/tool/test_telegram_files.py``), a refusal keeps the tool's
code, and neither the file nor the caption reaches a command line, journal or log."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from agent_guest import orchestrator
from agent_guest.control import ControlContext
from agent_guest.control_routes import orchestrator as routes
from agent_guest.orchestrator import LinuxTool, Orchestrator, Record
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, ControlClient
from tests.platform.guest.orchestrator.conftest import KEYS, OTHER_ID, FakeTool
from tests.platform.guest.orchestrator.test_orchestrator import Commands
from tests.platform.guest.orchestrator.test_routes import claim
from tests.platform.guest.orchestrator.test_telegram import ANSWER, COMMAND, PROMPT_ID, TASK_ID, ready, refused

__all__ = ["ready"]  # the fixture of test_telegram: the claimed orchestrator of the idle session

DATA = b"\x89PNG\r\n\x1a\nzebra-quartz-pixels"
CAPTION = "mach dafuer einen task, the secret word is zebra-quartz"
DESCRIBED = {"name": "screenshot.png", "type": "image/png", "caption": CAPTION, "album": "13579"}
PATH = f"/v1/sessions/{SESSION_ID}/orchestrator/telegram/file"
ROOT = Path(__file__).resolve().parents[4]


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


BODY = {"data": b64u(DATA), **DESCRIBED, "prompt_id": PROMPT_ID}


def test_the_file_goes_to_the_tool_on_stdin_with_its_description(ready: Orchestrator, tool: FakeTool) -> None:
    assert ready.telegram_file(SESSION_ID, DATA, {**DESCRIBED, "extra": "dropped"}, PROMPT_ID) == ANSWER
    assert tool.calls[-1] == ("telegram-prompt", "--session")
    assert tool.inputs[-1] == {
        "session_id": SESSION_ID,
        "task_id": TASK_ID,
        "text": "",
        "prompt_id": PROMPT_ID,
        "file": {**DESCRIBED, "data": b64u(DATA)},
    }


def test_another_session_or_an_orchestrator_not_claimed_gets_nothing(ready: Orchestrator, tool: FakeTool) -> None:
    calls = len(tool.calls)
    assert refused(lambda: ready.telegram_file(OTHER_ID, DATA, DESCRIBED, PROMPT_ID)).code == "not_found"
    ready._save(Record(SESSION_ID, "keys", KEYS, "x"))
    assert refused(lambda: ready.telegram_file(SESSION_ID, DATA, DESCRIBED, PROMPT_ID)).code == "state_conflict"
    assert len(tool.calls) == calls


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("invalid_argument", "request_invalid"),
        ("prompt_taken", "id_conflict"),
        ("not_orchestrator", "state_conflict"),
        ("hub_unreachable", "unavailable"),
    ],
)
def test_a_refusal_of_the_tool_keeps_its_code(ready: Orchestrator, tool: FakeTool, code: str, error: str) -> None:
    tool.fail[COMMAND] = code
    found = refused(lambda: ready.telegram_file(SESSION_ID, DATA, DESCRIBED, PROMPT_ID))
    assert (found.code, found.cause) == (error, code)


def test_an_answer_of_the_tool_outside_the_file_contract_is_unavailable(ready: Orchestrator, tool: FakeTool) -> None:
    tool.answers[COMMAND] = {"ok": True, **ANSWER, "scope_seq": 0}
    found = refused(lambda: ready.telegram_file(SESSION_ID, DATA, DESCRIBED, PROMPT_ID))
    assert (found.code, found.cause) == ("unavailable", "tool_failed")


def test_the_routes_bound_holds_the_largest_file_with_its_frame() -> None:
    """The request schema's `maxLength` is the base64url length of 20 MiB (Telegram's download bound), and the route's
    `FILE_MAX_BODY` holds that file with the longest name, type, caption and album."""
    contract = ROOT / "contracts/guest/orchestrator-telegram-file.request.json"
    schema = json.loads(contract.read_text(encoding="utf-8"))
    largest = len(b64u(b"\0" * 20 * 1024 * 1024))
    assert schema["properties"]["data"]["maxLength"] == largest
    longest = {
        "data": "a" * largest,
        "name": "é" * schema["properties"]["name"]["maxLength"],
        "type": "a/" + "b" * 125,
        "caption": "é" * schema["properties"]["caption"]["maxLength"],
        "album": "1" * 64,
        "prompt_id": PROMPT_ID,
    }
    assert len(json.dumps(longest).encode()) <= routes.FILE_MAX_BODY


@pytest.mark.usefixtures("orch", "session")
def test_the_route_over_the_control_socket(
    control_client: ControlClient, context: ControlContext, tool: FakeTool, orch: Orchestrator, session: Session
) -> None:
    assert control_client.request("POST", PATH, BODY).status == 404  # no orchestrator yet
    claim(control_client, context)
    orch.task = {SESSION_ID: TASK_ID}.get
    tool.answers[COMMAND] = {"ok": True, **ANSWER}
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (200, ANSWER)
    assert tool.inputs[-1]["file"] == {**DESCRIBED, "data": b64u(DATA)}
    tool.fail[COMMAND] = "invalid_argument"
    reply = control_client.request("POST", PATH, BODY)
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"cause": "invalid_argument"}})
    calls = len(tool.calls)
    for data in ("AAAAA", "AB", "AAB"):  # not canonical: refused before it is decoded, the tool never runs
        reply = control_client.request("POST", PATH, {**BODY, "data": data})
        assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"pointers": ["/data"]}})
    for body in (
        {},
        {**BODY, "data": ""},
        {**BODY, "type": "text/plain; charset=utf-8"},
        {**BODY, "album": "no spaces"},
        {key: value for key, value in BODY.items() if key != "album"},
        {**BODY, "caption": "c" * 4097},
        {**BODY, "text": "hi"},
    ):
        assert control_client.request("POST", PATH, body).status == 400, body
    assert len(tool.calls) == calls
    assert control_client.request("POST", f"/v1/sessions/{OTHER_ID}/orchestrator/telegram/file", BODY).status == 404


@pytest.mark.usefixtures("orch", "session")
def test_file_and_caption_reach_no_journal_and_no_log(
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
        assert BODY["data"] not in place


def test_linux_tool_gives_the_file_on_stdin_only_with_the_longer_bound(tmp_path: Path) -> None:
    """The file goes on stdin, never on the command line, and the tool's run is bound by `FILE_TOOL_TIMEOUT_SECONDS`
    (its upload in chunks through the relay); the runner waits for exactly that and the margin of the answer."""
    commands = Commands(stdout='{"ok": true, "event_id": "e", "scope_seq": 3, "session_id": "s"}\n')
    tool = LinuxTool(
        "/run/agent-guest/orch.sock", "/run/agent-orch/mcp.sock", state_dir=str(tmp_path), run_command=commands
    )
    given = {"session_id": SESSION_ID, "task_id": TASK_ID, "text": "", "prompt_id": PROMPT_ID}
    assert tool.run(list(orchestrator.TELEGRAM_COMMAND), {**given, "file": {**DESCRIBED, "data": b64u(DATA)}})
    argv, kwargs = commands.calls[0]
    assert not any("zebra-quartz" in word or b64u(DATA) in word for word in argv)
    assert b64u(DATA) in kwargs["input"]
    assert kwargs["timeout"] == orchestrator.FILE_TOOL_TIMEOUT_SECONDS > orchestrator.TOOL_TIMEOUT_SECONDS
