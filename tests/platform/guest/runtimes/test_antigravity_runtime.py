"""The ACP runtime of the third agent program (``agent_guest.antigravity_runtime``, ADR-1027) against a fake ``agy acp``
over real stdio pipes (``fake_agy.py``, the answer shapes probed against the pinned 1.5.30 binary); no network, no
program of the vendor."""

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
from agent_guest.codex_stdio import FailureCode, ProtocolFailure
from agent_guest.policy import Policy
from agent_guest.transcript import MAX_TEXT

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
        assert self.process.stdout is not None
        assert self.process.stdin is not None
        self.transport = rt.LineTransport(self.process.stdout, self.process.stdin)

    def notes(self) -> list[Any]:
        assert self.process.stdin is not None
        assert self.process.stderr is not None
        self.process.stdin.close()
        self.process.wait(10)
        return [json.loads(line) for line in self.process.stderr.read().decode().splitlines()]

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(10)
        self.transport.close()
        if self.process.stderr is not None:
            self.process.stderr.close()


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


def inside(kind: str, path: str) -> bool:
    return path.startswith("/srv/sessions/s/work/")


TOOLS = rt.ToolLists(
    frozenset({"read", "search", "think", "edit"}),
    ("run_command", "search_web", "read_url_content", "invoke_subagent"),
)
"""Tool lists as the hub sends them (`agent_hub.agents.programs.PROGRAM_TOOLS`, rule E-76); the guest holds none."""


def runtime(transport: Any, *, model: str | None = "gemini-4-neon-high", **options: Any) -> rt.AcpRuntime:
    options.setdefault("paths", inside)
    options.setdefault("tools", TOOLS)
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
    assert initialize["clientCapabilities"] == {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "terminal": False,
    }
    new = notes[1]["session/new"]
    assert new["cwd"] == "/srv/sessions/s/work"
    assert new["_meta"] == {"agy": {"disabledTools": list(TOOLS.disabled_tools)}}  # the hub's list, as it came
    # the platform's MCP server exactly as Claude Code gets it (images/mcp.json), with the run's token as bearer
    mcp = json.loads((Path(__file__).parents[4] / "images" / "mcp.json").read_text(encoding="utf-8"))
    claude = mcp["mcpServers"]["platform"]
    assert (claude["type"], claude["url"]) == ("http", rt.MCP_URL)
    assert claude["headers"] == {"Authorization": "Bearer ${PLATFORM_SESSION_TOKEN}"}
    assert new["mcpServers"] == [
        {
            "type": "http",
            "name": "platform",
            "url": "http://127.0.0.1:7700/mcp",
            "headers": [{"name": "Authorization", "value": f"Bearer {TOKEN}"}],
        }
    ]
    assert notes[2] == {"set_model": {"sessionId": "acp-session-1", "modelId": "gemini-4-neon-high"}}
    assert notes[3]["result"] == {"outcome": {"outcome": "selected", "optionId": "yes"}}  # edit: allowed
    assert notes[4]["result"] == {"outcome": {"outcome": "selected", "optionId": "no"}}  # execute: refused
    assert notes[5]["error"]["code"] == rt.METHOD_NOT_FOUND  # no file system for the program


def test_without_a_model_the_program_keeps_its_own_default(fake: Any) -> None:
    """ADR-1027 section 12 e: the hub named no model - no session/set_model, the guest picks none."""
    agy = fake("ok")
    assert runtime(agy.transport, model=None).start() == "acp-session-1"
    notes = agy.notes()
    assert [next(iter(note)) for note in notes[:2]] == ["initialize", "session/new"]
    assert not any("set_model" in note for note in notes)


def test_the_tool_lists_are_the_hubs(fake: Any) -> None:
    """Rule E-76: the disabled tools and the permitted kinds come from the start (`tools`), not from the guest."""
    agy = fake("ok")
    session = runtime(agy.transport, tools=rt.ToolLists(frozenset({"read"}), ("only_this",)))
    session.start()
    session.prompt("Say hello.")
    notes = agy.notes()
    assert notes[1]["session/new"]["_meta"] == {"agy": {"disabledTools": ["only_this"]}}
    assert notes[3]["result"] == {"outcome": {"outcome": "selected", "optionId": "no"}}  # edit: not a permitted kind


def test_interrupt_cancels_the_running_turn(fake: Any) -> None:
    agy = fake("cancel")
    session = runtime(agy.transport)
    session.start()
    result: list[rt.Outcome] = []
    thread = threading.Thread(target=lambda: result.append(session.prompt("long")))
    thread.start()
    assert session.interrupt() is True
    thread.join(10)
    assert result == [rt.Outcome(1, "cancelled", "")]
    notes = agy.notes()
    assert notes[-1] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "acp-session-1"}}


def test_a_conversation_is_loaded_when_the_program_offers_it(fake: Any) -> None:
    agy = fake("load")
    session = runtime(agy.transport, conversation="acp-old")
    assert session.start() == "acp-old"
    assert "session/load" in agy.notes()[1]


@pytest.mark.parametrize(
    ("scenario", "code"),
    [("old", "agent_start_failed"), ("nomcp", "agent_start_failed"), ("nomodel", "model_not_allowed")],
)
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


def test_a_request_to_a_program_that_has_already_ended_fails_the_session_the_same_way(
    fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The program ends after its first answer, and the second request is written only then: nobody reads the pipe."""
    agy = fake("exit")
    send = agy.transport.send

    def after_the_end(message: dict[str, Any]) -> None:
        if message["method"] != "initialize":
            agy.process.wait(10)
        send(message)

    monkeypatch.setattr(agy.transport, "send", after_the_end)
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(agy.transport).start()
    assert error.value.code == "agent_exited"
    assert isinstance(error.value.__cause__, BrokenPipeError)
    agy.close()  # the unread request is still in the buffer: closing writes it once more
    assert (agy.process.stdin.closed, agy.process.stdout.closed) == (True, True)


@pytest.mark.parametrize("model", ["", " gemini", "gemini 4", "-gemini", "a" * 129])
def test_a_malformed_model_is_refused_and_none_stays_none(model: str) -> None:
    """Which models a session may run is the hub's list (`agent_hub.agents.programs`); the guest checks the form only
    and never names a default of its own (ADR-1027 section 12 e)."""
    with pytest.raises(rt.RuntimeFailure) as error:
        rt.model_of(model)
    assert error.value.code == "model_not_allowed"
    assert rt.model_of(None) is None
    for effort in ("low", "medium", "high", "xhigh"):
        assert rt.model_of(f"gemini-4-neon-{effort}") == f"gemini-4-neon-{effort}"
    assert not hasattr(rt, "DEFAULT_MODEL")


def test_command_line_environment_and_settings_carry_no_login_and_only_the_gateway() -> None:
    assert rt.argv() == ["/opt/agy/agy", "acp", "--process-per-session", "--disable-telemetry"]
    assert "--login" not in rt.argv()
    assert rt.environment(TOKEN) == {
        "GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:7700/model/google",
        "GEMINI_API_KEY": TOKEN,
    }
    assert json.loads(rt.settings_text()) == {"disableSlashCommands": True, "modelProvider": "gemini"}


def test_the_capability_is_only_the_exact_attested_one(tmp_path: Path) -> None:
    build = tmp_path / "build.json"
    assert rt.load_capability(str(build)) is None
    values: tuple[object, ...] = ({}, [], {"antigravity_cli": {"capability": rt.CAPABILITY, "sha256": "0" * 64}})
    for value in values:
        build.write_text(json.dumps(value), encoding="utf-8")
        assert rt.load_capability(str(build)) is None
    build.write_text("{", encoding="utf-8")
    assert rt.load_capability(str(build)) is None
    build.write_text(
        json.dumps({"antigravity_cli": {"capability": rt.CAPABILITY, "sha256": rt.SHA256}}), encoding="utf-8"
    )
    assert rt.load_capability(str(build)) == rt.Capability()


def test_the_capability_names_the_pins_of_the_image(repo_root: Path) -> None:
    versions = json.loads((repo_root / "images" / "versions.json").read_text(encoding="utf-8"))
    assert f"antigravity-cli-{versions['agy']}" == rt.CAPABILITY
    assert versions["agy_tarball_sha256"] == rt.SHA256


class Scripted:
    """A transport that plays fixed answers and records what was sent."""

    def __init__(self, *answers: dict[str, Any] | None) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def send(self, message: Any) -> None:
        self.sent.append(dict(message))

    def receive(self, timeout: float | None) -> dict[str, Any] | None:
        return self.answers.pop(0) if self.answers else None


HTTP = {"mcpCapabilities": {"http": True}}
START = (
    {"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": HTTP}},
    {"id": 2, "result": {"sessionId": "s1", "models": {"availableModels": [{"modelId": "gemini-4-neon-high"}, "j"]}}},
    {"id": 3, "result": {}},
)


def started(*answers: dict[str, Any] | None) -> tuple[rt.AcpRuntime, Scripted]:
    transport = Scripted(*START, *answers)
    session = runtime(transport, conversation="no-load-offered")
    session.start()
    return session, transport


def chunk(text: object, session: str = "s1") -> dict[str, Any]:
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    return {"method": "session/update", "params": {"sessionId": session, "update": update}}


def test_wire_edge_cases_are_handled_closed() -> None:
    session, transport = started(
        {"result": {}},  # an answer to nothing we asked
        {"method": "session/update", "params": "junk"},
        {"method": "session/update", "params": {"sessionId": "s1", "update": {"sessionUpdate": 5, "content": "x"}}},
        chunk(5),
        {"method": "other/notice"},
        {
            "id": 77,
            "method": "session/request_permission",
            "params": {"toolCall": "x", "options": [{"kind": "reject_once"}]},
        },
        {"id": 78, "method": "terminal/create", "params": {}},
        {"id": 4, "result": {"stopReason": "end_turn"}},
    )
    assert session.prompt("hi") == rt.Outcome(1, "end_turn", "")
    assert session.updates == 2
    assert {"jsonrpc": "2.0", "id": 77, "result": {"outcome": {"outcome": "cancelled"}}} in transport.sent
    assert transport.sent[-1]["id"] == 78
    assert transport.sent[-1]["error"]["code"] == rt.METHOD_NOT_FOUND


def test_assistant_text_is_bounded() -> None:
    session, _ = started(chunk("a" * MAX_TEXT), chunk("b"), {"id": 4, "result": {"stopReason": "end_turn"}})
    outcome = session.prompt("hi")
    assert outcome.truncated is True
    assert len(outcome.text) == MAX_TEXT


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
    transport = Scripted(
        {"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": HTTP}}, {"id": 2, "result": {"sessionId": ""}}
    )
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(transport).start()
    assert error.value.code == "agent_start_failed"
    fresh = runtime(Scripted())
    assert fresh.interrupt() is False
    assert fresh.transport.sent == []  # type: ignore[attr-defined]
    with pytest.raises(rt.RuntimeFailure):
        fresh.prompt("x")
    with pytest.raises(rt.RuntimeFailure) as model:
        runtime(Scripted(), model="no such model").start()
    assert model.value.code == "model_not_allowed"


@pytest.mark.parametrize("access", ["subscription", "platform"])
def test_only_the_api_key_mode_starts_and_nothing_is_sent_otherwise(access: str) -> None:
    transport = Scripted()
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(transport, access=access).start()
    assert (error.value.code, error.value.detail) == ("combination_unavailable", "relay")
    assert transport.sent == []


def test_a_failing_setup_call_is_agent_start_failed() -> None:
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(Scripted({"id": 1, "error": {"code": -1}})).start()
    assert error.value.code == "agent_start_failed"


def test_line_transport_ends_on_garbage_oversized_or_closed_output() -> None:
    out = io.BytesIO()
    for raw in (b"", b"not json\n", b"[1]\n", b"x" * (rt.MAX_LINE + 2)):
        assert rt.LineTransport(io.BytesIO(raw), out).receive(1.0) is None
    assert rt.LineTransport(io.BytesIO(b'\n{"a":1}\n'), out).receive(None) == {"a": 1}
    rt.LineTransport(io.BytesIO(), out).send({"b": "\u00e9"})
    assert out.getvalue() == b'{"b":"\\u00e9"}\n'


class Pipe:
    """The session manager's byte transport (``codex_runtime.PipeTransport``) as a double."""

    def __init__(self, *chunks: bytes | BaseException) -> None:
        self.chunks = list(chunks)
        self.written = bytearray()
        self.closed = False
        self.timeouts: list[float] = []

    def write(self, data: bytes) -> None:
        self.written.extend(data)

    def read(self, size: int, timeout: float) -> bytes:
        self.timeouts.append(timeout)
        if not self.chunks:
            return b""
        found = self.chunks.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    def close(self) -> None:
        self.closed = True


def test_chunk_transport_frames_lines_across_reads() -> None:
    pipe = Pipe(b'{"a"', b':1}\n\n{"b":2}\n', b"[3]\n")
    transport = rt.ChunkTransport(pipe)
    assert transport.receive(5.0) == {"a": 1}
    assert transport.receive(None) == {"b": 2}
    assert transport.receive(5.0) is None  # no JSON object
    assert transport.receive(5.0) is None  # end of output
    assert pipe.timeouts == [5.0, 5.0, 5.0, 5.0]  # the first line took two reads; the second came with it
    transport.send({"x": 1})
    assert bytes(pipe.written) == b'{"x":1}\n'
    assert rt.ChunkTransport(Pipe(TimeoutError())).receive(1.0) is None
    assert rt.ChunkTransport(Pipe(OSError())).receive(1.0) is None
    assert rt.ChunkTransport(Pipe(b"x" * (rt.MAX_LINE + 1))).receive(1.0) is None
    assert rt.ChunkTransport(Pipe(b"{}\n")).receive(None) == {}


def acp(*answers: dict[str, Any] | None, instructions: str | None = None) -> tuple[rt.AcpSession, Scripted, list[int]]:
    transport = Scripted(*answers)
    closed: list[int] = []
    session = rt.AcpSession(runtime(transport), lambda: closed.append(1), instructions)
    return session, transport, closed


def test_the_worker_session_records_each_turn_once_and_replays_a_repeated_prompt() -> None:
    session, transport, _ = acp(
        *START,
        chunk("Hi."),
        {"id": 4, "result": {"stopReason": "end_turn"}},
        {"id": 5, "result": {"stopReason": "cancelled"}},
        {"id": 6, "result": {"stopReason": "refusal"}},
        instructions="RULES",
    )
    assert session.start().thread_id == "s1"
    first = session.turn("p1", "hello")
    assert first.record is not None
    assert first.record.body["text"] == "Hi."
    assert first.failure is None
    assert first.record.kind == "session.output"
    assert first.turn_id == "acp-1"
    prompt = next(m for m in transport.sent if m.get("method") == "session/prompt")
    assert prompt["params"]["prompt"] == [{"type": "text", "text": "RULES\n\nhello"}]
    assert session.turn("p1", "hello").replayed is True
    assert session.turn("p2", "x").failure.code == FailureCode.INTERRUPTED  # type: ignore[union-attr]
    later = [m for m in transport.sent if m.get("method") == "session/prompt"][1]
    assert later["params"]["prompt"] == [{"type": "text", "text": "x"}]  # the rules only once
    assert session.turn("p3", "y").failure.code == FailureCode.TURN_FAILED  # type: ignore[union-attr]
    assert session.turn("bad id!", "y").failure.code == FailureCode.INVALID_PROMPT  # type: ignore[union-attr]
    assert session.turn("p4", 5).failure.code == FailureCode.INVALID_PROMPT  # type: ignore[union-attr]


def test_the_worker_session_marks_truncated_output() -> None:
    session, _, _ = acp(*START, chunk("a" * (MAX_TEXT + 1)), {"id": 4, "result": {"stopReason": "end_turn"}})
    session.start()
    result = session.turn("p1", "x")
    assert result.truncated is True
    assert result.record is not None
    assert result.record.body["truncated"] is True


def test_a_program_that_ends_mid_turn_closes_the_worker_session() -> None:
    session, _, closed = acp(*START)
    session.start()
    result = session.turn("p1", "x")
    assert result.failure.code == FailureCode.PROCESS_EXITED  # type: ignore[union-attr]
    assert closed == [1]
    assert session.turn("p2", "x").failure.code == FailureCode.CLOSED  # type: ignore[union-attr]
    assert session.interrupt().failure.code == FailureCode.CLOSED  # type: ignore[union-attr]
    assert session.teardown().already_closed is True


@pytest.mark.parametrize(
    ("answers", "code"),
    [((), FailureCode.PROCESS_EXITED), (({"id": 1, "error": {}},), FailureCode.INVALID_CONFIGURATION)],
)
def test_a_failed_start_is_a_typed_failure_and_closes(answers: tuple[Any, ...], code: FailureCode) -> None:
    session, _, closed = acp(*answers)
    assert session.start().failure.code == code  # type: ignore[union-attr]
    assert closed == [1]


@pytest.mark.parametrize("gone", [BrokenPipeError(), ValueError("write to closed file")])
def test_a_write_to_an_ended_program_is_a_typed_failure_of_the_worker_session(
    monkeypatch: pytest.MonkeyPatch, gone: Exception
) -> None:
    """At the start, for a prompt, for the answer to a request of the program and for an interrupt."""

    def ends_before(transport: Scripted, method: str | None) -> None:
        send = transport.send

        def write(message: Any) -> None:
            if message.get("method") == method:
                raise gone
            send(message)

        monkeypatch.setattr(transport, "send", write)

    first, transport, closed = acp(*START)
    ends_before(transport, "session/new")
    assert first.start().failure == ProtocolFailure(FailureCode.PROCESS_EXITED)
    assert closed == [1]
    for method in ("session/prompt", None):
        session, transport, closed = acp(*START, {"id": 78, "method": "terminal/create", "params": {}})
        session.start()
        ends_before(transport, method)
        assert session.turn("p1", "x").failure == ProtocolFailure(FailureCode.PROCESS_EXITED)
        assert (closed, session._running) == ([1], None)
        assert session.turn("p1", "x").replayed is True
    session, transport, closed = acp(*START)
    session.start()
    ends_before(transport, "session/cancel")
    session._running = "p1"
    assert session.interrupt().failure == ProtocolFailure(FailureCode.PROCESS_EXITED)
    assert closed == []  # the turn that runs ends the session itself


def test_interrupt_and_running_guard_of_the_worker_session() -> None:
    session, transport, _ = acp(*START)
    session.start()
    assert session.interrupt().failure.code == FailureCode.NO_ACTIVE_TURN  # type: ignore[union-attr]
    session._running = "p1"
    assert session.turn("p2", "x").failure.code == FailureCode.ALREADY_RUNNING  # type: ignore[union-attr]
    found = session.interrupt()
    assert found.sent is True
    assert found.thread_id == "s1"
    assert transport.sent[-1]["method"] == "session/cancel"


def test_a_failing_close_is_teardown_failed_and_the_replay_is_bounded() -> None:
    def broken() -> None:
        raise OSError("gone")

    session = rt.AcpSession(runtime(Scripted()), broken)
    assert session.teardown().failure.code == FailureCode.TEARDOWN_FAILED  # type: ignore[union-attr]
    answers = [{"id": 4 + n, "result": {"stopReason": "end_turn"}} for n in range(rt.REMEMBERED_PROMPTS + 2)]
    many, _, _ = acp(*START, *answers)
    many.start()
    for index in range(rt.REMEMBERED_PROMPTS + 2):
        many.turn(f"p{index}", "x")
    assert len(many._prompts) == rt.REMEMBERED_PROMPTS
    assert "p0" not in many._prompts


@pytest.mark.parametrize(
    "capabilities", ["x", {}, {"mcpCapabilities": "x"}, {"mcpCapabilities": {}}, {"mcpCapabilities": {"http": 1}}]
)
def test_a_program_without_http_mcp_servers_never_gets_a_session(capabilities: object) -> None:
    transport = Scripted({"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": capabilities}})
    with pytest.raises(rt.RuntimeFailure) as error:
        runtime(transport).start()
    assert error.value.code == "agent_start_failed"
    assert [message["method"] for message in transport.sent] == ["initialize"]


def test_a_loaded_conversation_gets_the_same_servers_and_tool_filter() -> None:
    transport = Scripted(
        {"id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {**HTTP, "loadSession": True}}},
        {"id": 2, "result": {"models": {"availableModels": [{"modelId": "gemini-4-neon-high"}]}}},
        {"id": 3, "result": {}},
    )
    assert runtime(transport, conversation="old").start() == "old"
    load = transport.sent[1]
    assert load["method"] == "session/load"
    assert load["params"]["sessionId"] == "old"
    assert load["params"]["_meta"] == {"agy": {"disabledTools": list(TOOLS.disabled_tools)}}
    assert load["params"]["mcpServers"][0]["headers"] == [{"name": "Authorization", "value": f"Bearer {TOKEN}"}]


def permission(call: object, *options: dict[str, Any]) -> dict[str, Any]:
    offered = options or (
        {"optionId": "yes", "kind": "allow_once"},
        {"optionId": "no", "kind": "reject_once"},
    )
    return {"id": 50, "method": "session/request_permission", "params": {"toolCall": call, "options": list(offered)}}


def answer_to(call: object, *options: dict[str, Any], paths: Any = inside) -> dict[str, Any]:
    session, transport = started(permission(call, *options), {"id": 4, "result": {"stopReason": "end_turn"}})
    session.paths = paths
    session.prompt("x")
    found = next(message for message in transport.sent if message.get("id") == 50)
    outcome: dict[str, Any] = found["result"]["outcome"]
    return outcome


YES = {"outcome": "selected", "optionId": "yes"}
NO = {"outcome": "selected", "optionId": "no"}
WORK = "/srv/sessions/s/work/a.txt"


@pytest.mark.parametrize(
    ("call", "outcome"),
    [
        ({"kind": "edit", "locations": [{"path": WORK}]}, YES),
        ({"kind": "edit", "locations": [{"path": WORK}, {"path": "/etc/passwd"}]}, NO),
        ({"kind": "edit", "locations": []}, NO),  # an edit names what it changes
        ({"kind": "edit"}, NO),
        ({"kind": "edit", "locations": "x"}, NO),
        ({"kind": "edit", "locations": ["x"]}, NO),
        ({"kind": "edit", "locations": [{"path": 5}]}, NO),
        ({"kind": "read"}, YES),
        ({"kind": "read", "locations": [{"path": WORK}]}, YES),
        ({"kind": "read", "locations": [{"path": "/etc/shadow"}]}, NO),
        ({"kind": "search", "locations": [{"path": "/srv/sessions/other/work"}]}, NO),
        ({"kind": "think"}, YES),
        ({"kind": "execute", "locations": [{"path": WORK}]}, NO),
        ({"kind": "fetch"}, NO),
        ({"kind": "delete", "locations": [{"path": WORK}]}, NO),
        ({"kind": "move", "locations": [{"path": WORK}]}, NO),
        ({"kind": "other"}, NO),
        ({}, NO),
        ("x", NO),
    ],
)
def test_a_permission_is_granted_only_for_a_permitted_kind_and_locations_the_guest_allows(
    call: object, outcome: dict[str, Any]
) -> None:
    assert answer_to(call) == outcome


def test_the_location_check_gets_the_kind_and_the_default_check_allows_nothing() -> None:
    asked: list[tuple[str, str]] = []

    def record(kind: str, path: str) -> bool:
        asked.append((kind, path))
        return True

    assert answer_to({"kind": "search", "locations": [{"path": "/w/a"}, {"path": "/w/b"}]}, paths=record) == YES
    assert asked == [("search", "/w/a"), ("search", "/w/b")]
    default = rt.AcpRuntime(transport=Scripted(), workspace="/w", token=TOKEN, model_id=None)
    assert default.paths("read", "/w/a") is False
    assert default.tools == rt.ToolLists()  # without the hub's lists no kind is permitted
    no_reject = ({"optionId": "yes", "kind": "allow_once"},)
    assert answer_to({"kind": "execute"}, *no_reject) == {"outcome": "cancelled"}
    always = ({"optionId": "y", "kind": "allow_always"}, {"optionId": "n", "kind": "reject_always"})
    assert answer_to({"kind": "think"}, *always) == {"outcome": "cancelled"}  # never "always"
    assert answer_to({"kind": "fetch"}, *always) == {"outcome": "selected", "optionId": "n"}
    assert answer_to({"kind": "think"}, {"optionId": 5, "kind": "allow_once"}) == {"outcome": "cancelled"}


def test_path_check_decides_with_the_guest_policy_and_the_program_names(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (work / "a.txt").write_text("a")
    (work / "link").symlink_to("/etc")
    (work / ".agents").mkdir()
    (work / "cfg").symlink_to(work / ".agents")
    harness = tmp_path / "harness.md"
    allowed = rt.path_check(Policy(str(work), str(harness)))
    assert allowed("edit", f"{work}/cfg/mcp_config.json") is False  # the name as resolved
    assert allowed("edit", f"{work}/.agents/../a.txt") is False  # the name as asked
    assert allowed("edit", f"{work}/a.txt") is True
    assert allowed("edit", f"{work}/docs/new.md") is True
    assert allowed("edit", "docs/relative.md") is True
    for name in (".agents/mcp_config.json", ".gemini/settings.json", ".codex/config.toml", "GEMINI.md", "x/.Agents/y"):
        assert allowed("edit", f"{work}/{name}") is False, name
    for name in ("AGENTS.md", ".claude/settings.json", ".git/config", ".mcp.json", "CLAUDE.md"):
        assert allowed("edit", f"{work}/{name}") is False, name  # the policy's own names
    assert allowed("edit", str(work)) is False  # strictly inside
    assert allowed("edit", f"{work}/link/passwd") is False
    assert allowed("edit", f"{work}/../escape.txt") is False
    assert allowed("edit", "/etc/passwd") is False
    assert allowed("read", f"{work}/a.txt") is True
    assert allowed("read", f"{work}/GEMINI.md") is True  # only an edit is refused for the program's names
    assert allowed("search", str(work)) is True
    assert allowed("read", str(harness)) is True
    assert allowed("read", "/etc/shadow") is False
    assert allowed("read", f"{work}/link/shadow") is False
    no_writes = rt.path_check(Policy(str(work), str(harness), writes=False))
    assert no_writes("edit", f"{work}/a.txt") is False
    assert no_writes("read", f"{work}/a.txt") is True


def test_session_builds_the_worker_session_over_the_unit_pipe() -> None:
    pipe = Pipe()
    built = rt.session(pipe, "/w", TOKEN, model_id=None, access="api_key", paths=inside, instructions="R", tools=TOOLS)
    assert built.instructions == "R"
    assert built.runtime.model_id is None
    assert built.runtime.paths is inside
    assert built.runtime.tools is TOOLS
    built.teardown()
    assert pipe.closed is True
