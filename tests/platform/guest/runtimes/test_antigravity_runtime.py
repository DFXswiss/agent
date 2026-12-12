"""The ACP runtime of the third agent program (``agent_guest.antigravity_runtime``, ADR-1027) against a fake ``agy acp``
over real stdio pipes (``fake_agy.py``); no network, no program of the vendor."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_guest import antigravity_runtime as rt

FAKE = Path(__file__).with_name("fake_agy.py")
TOKEN = "c2Vzc2lvbi10b2tlbi1mb3ItdGVzdHMtb25seS01Njc4"


class Fake:
    def __init__(self, scenario: str) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-I", str(FAKE), scenario],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self.process.stdout is not None and self.process.stdin is not None
        self.transport = rt.LineTransport(self.process.stdout, self.process.stdin)

    def notes(self) -> list[Any]:
        assert self.process.stdin is not None and self.process.stderr is not None
        self.process.stdin.close()
        self.process.wait(10)
        return [json.loads(line) for line in self.process.stderr.read().decode().splitlines()]

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(10)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                stream.close()


@pytest.fixture
def fake() -> Iterator[Any]:
    started: list[Fake] = []

    def start(scenario: str) -> Fake:
        found = Fake(scenario)
        started.append(found)
        return found

    yield start
    for found in started:
        found.close()


def runtime(transport: Any, *, model: str = "gemini-4-neon-high", **options: Any) -> rt.AcpRuntime:
    return rt.AcpRuntime(transport=transport, workspace="/srv/sessions/s/work", token=TOKEN, model_id=model, **options)


def test_a_session_starts_runs_a_turn_and_answers_the_programs_requests_by_the_policy(fake: Any) -> None:
    agy = fake("ok")
    events: list[tuple[str, dict[str, Any]]] = []
    session = runtime(agy.transport, sink=lambda kind, body: events.append((kind, body)))
    assert session.start() == "acp-session-1"
    outcome = session.prompt("Say hello.")
    assert outcome == rt.Outcome(1, "end_turn", "Hello.")
    assert session.updates == 2  # the foreign session's update is not counted
    assert events == [("update", {"kind": "agent_message_chunk"})] * 2 + [
        ("turn.ended", {"turn": 1, "stop_reason": "end_turn"})
    ]
    notes = agy.notes()
    initialize = notes[0]["initialize"]
    assert initialize["protocolVersion"] == 1
    assert initialize["clientCapabilities"] == {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
    new = notes[1]["session/new"]
    assert new["cwd"] == "/srv/sessions/s/work"
    assert new["mcpServers"] == [
        {
            "type": "http",
            "name": "platform",
            "url": "http://127.0.0.1:7700/mcp",
            "headers": [{"name": "Authorization", "value": f"Bearer {TOKEN}"}],
        }
    ]
    assert notes[2] == {"set_model": {"sessionId": "acp-session-1", "modelId": "gemini-4-neon"}}
    assert notes[3]["result"] == {"outcome": {"outcome": "selected", "optionId": "yes"}}  # edit: allowed
    assert notes[4]["result"] == {"outcome": {"outcome": "selected", "optionId": "no"}}  # execute: refused
    assert notes[5]["error"]["code"] == rt.METHOD_NOT_FOUND  # no file system for the program
    assert session.replay(0) == [outcome] and session.replay(1) == []


def test_interrupt_cancels_the_running_turn(fake: Any) -> None:
    agy = fake("cancel")
    session = runtime(agy.transport)
    session.start()
    result: list[rt.Outcome] = []
    thread = threading.Thread(target=lambda: result.append(session.prompt("long")))
    thread.start()
    session.interrupt()
    thread.join(10)
    assert result == [rt.Outcome(1, "cancelled", "")]
    notes = agy.notes()
    assert notes[-1] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "acp-session-1"}}


def test_a_conversation_is_loaded_when_the_program_offers_it(fake: Any) -> None:
    agy = fake("load")
    session = runtime(agy.transport, conversation="acp-old")
    assert session.start() == "acp-old"
    assert "session/load" in agy.notes()[1]


@pytest.mark.parametrize(("scenario", "code"), [("old", "agent_start_failed"), ("nomodel", "model_not_allowed")])
def test_a_program_that_cannot_run_the_combination_fails_without_fallback(fake: Any, scenario: str, code: str) -> None:
    session = runtime(fake(scenario).transport)
    with pytest.raises(rt.RuntimeFailure) as error:
        session.start()
    assert error.value.code == code


def test_a_program_that_ends_fails_the_session(fake: Any) -> None:
    session = runtime(fake("exit").transport)
    with pytest.raises(rt.RuntimeFailure) as error:
        session.start()
    assert error.value.code == "agent_exited"


@pytest.mark.parametrize("model", ["gemini-3-pro", "gemini-4-neon-max", "gemini-4-neon-", "gpt-6", ""])
def test_only_the_neon_model_with_a_known_effort_is_accepted(model: str) -> None:
    with pytest.raises(rt.RuntimeFailure) as error:
        rt.split_model(model)
    assert error.value.code == "model_not_allowed"
    assert rt.split_model("gemini-4-neon") == ("gemini-4-neon", None)
    for effort in ("low", "medium", "high", "xhigh"):
        assert rt.split_model(f"gemini-4-neon-{effort}") == ("gemini-4-neon", effort)


def test_command_line_environment_and_settings_carry_no_login_and_only_the_gateway() -> None:
    assert rt.argv() == ["/opt/agy/agy", "acp"]
    assert rt.environment(TOKEN) == {"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:7700/model/google", "GEMINI_API_KEY": TOKEN}
    assert json.loads(rt.settings("high")) == {
        "autoUpdate": False,
        "disableSlashCommands": True,
        "effort": "high",
        "modelProvider": "gemini",
        "telemetry": False,
    }
    assert "effort" not in json.loads(rt.settings(None))


class Scripted:
    """A transport that plays fixed answers and records what was sent."""

    def __init__(self, *answers: dict[str, Any] | None) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def send(self, message: Any) -> None:
        self.sent.append(dict(message))

    def receive(self, timeout: float | None) -> dict[str, Any] | None:
        return self.answers.pop(0) if self.answers else None


def started(*answers: dict[str, Any] | None) -> tuple[rt.AcpRuntime, Scripted]:
    models = {"availableModels": [{"modelId": "gemini-4-neon"}, "junk"]}
    transport = Scripted(
        {"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": "x"}},
        {"id": 2, "result": {"sessionId": "s1", "models": models}},
        {"id": 3, "result": {}},
        *answers,
    )
    session = runtime(transport, conversation="no-load-offered")
    session.start()
    return session, transport


def test_wire_edge_cases_are_handled_closed() -> None:
    session, transport = started(
        {"result": {}},  # an answer to nothing we asked
        {"method": "session/update", "params": "junk"},
        {"method": "session/update", "params": {"sessionId": "s1", "update": {"sessionUpdate": 5, "content": "x"}}},
        {
            "method": "session/update",
            "params": {"sessionId": "s1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": 5}}},
        },
        {"method": "other/notice"},
        {"id": 77, "method": "session/request_permission", "params": {"toolCall": "x", "options": [{"kind": "reject_once"}]}},
        {"id": 4, "result": {"stopReason": "end_turn"}},
    )
    assert session.prompt("hi") == rt.Outcome(1, "end_turn", "")
    assert session.updates == 2
    assert {"jsonrpc": "2.0", "id": 77, "result": {"outcome": {"outcome": "cancelled"}}} in transport.sent


@pytest.mark.parametrize(
    "answer",
    [{"id": 4, "result": {"stopReason": "weird"}}, {"id": 4, "error": {"code": 1}}, {"id": 4, "result": []}, None],
)
def test_a_turn_that_ends_wrongly_is_agent_exited(answer: dict[str, Any] | None) -> None:
    session, _ = started(answer)
    with pytest.raises(rt.RuntimeFailure) as error:
        session.prompt("hi")
    assert error.value.code == "agent_exited"


def test_start_fails_without_a_session_id_and_prompt_or_interrupt_need_a_started_session() -> None:
    transport = Scripted({"id": 1, "result": {"protocolVersion": 1}}, {"id": 2, "result": {"sessionId": ""}})
    session = runtime(transport)
    with pytest.raises(rt.RuntimeFailure) as error:
        session.start()
    assert error.value.code == "agent_start_failed"
    fresh = runtime(Scripted())
    fresh.interrupt()
    assert fresh.transport.sent == []  # type: ignore[attr-defined]
    with pytest.raises(rt.RuntimeFailure):
        fresh.prompt("x")
    with pytest.raises(rt.RuntimeFailure) as model:
        runtime(Scripted(), model="x").start()
    assert model.value.code == "model_not_allowed"


@pytest.mark.parametrize("access", ["subscription", "platform"])
def test_only_the_api_key_mode_starts_and_nothing_is_sent_otherwise(access: str) -> None:
    transport = Scripted()
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(transport, access=access).start()
    assert (error.value.code, error.value.detail) == ("combination_unavailable", "relay")
    assert transport.sent == []


def test_a_failing_setup_call_is_agent_start_failed() -> None:
    transport = Scripted({"id": 1, "error": {"code": -1}})
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(transport).start()
    assert error.value.code == "agent_start_failed"


def test_outcomes_are_bounded() -> None:
    answers = [{"id": 4 + index, "result": {"stopReason": "end_turn"}} for index in range(rt.MAX_OUTCOMES + 3)]
    session, _ = started(*answers)
    for _ in range(rt.MAX_OUTCOMES + 3):
        session.prompt("x")
    assert len(session.outcomes) == rt.MAX_OUTCOMES
    assert session.replay(0)[0].turn == 4


def test_line_transport_ends_on_garbage_oversized_or_closed_output() -> None:
    out = io.BytesIO()
    for raw in (b"", b"not json\n", b"[1]\n", b"x" * (rt.MAX_LINE + 2)):
        assert rt.LineTransport(io.BytesIO(raw), out).receive(1.0) is None
    assert rt.LineTransport(io.BytesIO(b"\n{\"a\":1}\n"), out).receive(None) == {"a": 1}
    rt.LineTransport(io.BytesIO(), out).send({"b": "\u00e9"})
    assert out.getvalue() == b'{"b":"\\u00e9"}\n'
