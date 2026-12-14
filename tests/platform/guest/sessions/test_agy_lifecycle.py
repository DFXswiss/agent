"""Hermetic guest lifecycle of the third agent program (ADR-1027 section 9): its session runs ``agy acp`` in the same
transient unit as the other programs, in pipe mode, driven by the worker of the second program.

No provider and no real executable: a fake unit runner speaks ACP (answer shapes probed against the pinned 1.5.30
binary) and records the closed systemd command production code assembles. The relay upstream of #1030 is stood in for
by ``relay.relay_upstream``.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_guest import antigravity_runtime, relay, sessions, toolsready
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_guest.sandbox import settings, unit
from agent_hub.agents import programs
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import RULES, SESSION, request

FOLLOW_UP = "01a1ee56-5e00-7008-8f1b-340691d99f08"
HUB_TOOLS = programs.state_tools("antigravity-cli")
"""The hub's tool lists of the program (`agent_hub.agents.programs`, rule E-76), as the runner passes them."""


def agy_request(**changes: Any) -> dict[str, Any]:
    body = request(
        agent_program="antigravity-cli",
        tools=HUB_TOOLS,
        model={"access": "api_key", "model_id": "gemini-4-neon-high", "env": {}},
    )
    body.update(changes)
    return body


@pytest.fixture(autouse=True)
def relay_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "relay_upstream", lambda: True)


def records(context: ControlContext, kind: str) -> list[dict[str, Any]]:
    found, _ = context.journal.read(after=0, limit=1000)
    return [record["body"] for record in found if record["kind"] == kind]


def wait_for(predicate: Any) -> None:
    deadline = time.monotonic() + 5
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


def state_of(context: ControlContext) -> str | None:
    session = context.state.session(SESSION)
    return None if session is None else session.state


class FakeAcp:
    """A minimal ``agy acp`` over the unit's byte transport; every prompt gets one text chunk."""

    def __init__(
        self, models: tuple[str, ...] = ("gemini-4-neon-high",), listed: Callable[[], None] | None = None
    ) -> None:
        self.models = models
        self.listed = listed
        """The program's ``tools/list`` on the guest's MCP server while its ACP session opens (None: never)."""
        self.messages: list[bytes] = []
        self.requests: list[dict[str, Any]] = []
        self.closed = False
        self.turn = 0
        self.condition = threading.Condition()

    def write(self, data: bytes) -> None:
        for line in data.splitlines():
            self._answer(json.loads(line))

    def _answer(self, message: dict[str, Any]) -> None:
        self.requests.append(message)
        method, request_id = message.get("method"), message.get("id")
        answers: list[dict[str, Any]] = []
        if method == "initialize":
            capabilities = {"mcpCapabilities": {"http": True}}
            answers.append({"id": request_id, "result": {"protocolVersion": 1, "agentCapabilities": capabilities}})
        elif method == "session/new":
            if self.listed is not None:
                self.listed()
            available = [{"modelId": name} for name in self.models]
            answers.append(
                {"id": request_id, "result": {"sessionId": "acp-1", "models": {"availableModels": available}}}
            )
        elif method == "session/set_model":
            answers.append({"id": request_id, "result": {}})
        elif method == "session/prompt":
            self.turn += 1
            chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"answer {self.turn}"}}
            answers.extend(
                (
                    {"method": "session/update", "params": {"sessionId": "acp-1", "update": chunk}},
                    {"id": request_id, "result": {"stopReason": "end_turn"}},
                )
            )
        with self.condition:
            self.messages.extend((json.dumps(answer) + "\n").encode() for answer in answers)
            self.condition.notify_all()

    def read(self, size: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        with self.condition:
            while not self.messages and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.condition.wait(remaining)
            if not self.messages:
                return b""
            return self.messages.pop(0)

    def close(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()


@dataclass
class FakeUnitProcess:
    transport: FakeAcp

    def poll(self) -> int | None:
        return 0 if self.transport.closed else None


@dataclass
class FakeLauncher:
    models: tuple[str, ...] = ("gemini-4-neon-high",)
    calls: list[tuple[list[str], dict[str, str]]] = field(default_factory=list)
    process: FakeUnitProcess | None = None
    listed: Callable[[], None] | None = None
    lists: bool = True

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> FakeUnitProcess:
        self.calls.append((list(argv), dict(env)))
        self.process = FakeUnitProcess(FakeAcp(self.models, self.listed if self.lists else None))
        return self.process


def list_tools(manager: sessions.SessionManager) -> Callable[[], None]:
    """The program lists the platform tools with its run's token (what the guest's MCP server reports, HOT-09)."""

    def listed() -> None:
        session = manager.context.state.session(SESSION)
        assert session is not None
        toolsready.mark(manager.context, SESSION, len(settings.MCP_TOOLS), session.token_sha256)

    return listed


def enable(manager: sessions.SessionManager, launcher: FakeLauncher) -> None:
    manager.agy_capability = antigravity_runtime.Capability()
    manager.codex_launcher = launcher
    launcher.listed = list_tools(manager)


def test_the_program_runs_in_the_session_sandbox_with_the_gateway_as_its_only_model_access(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: Any,
    session_paths: sessions.Paths,
) -> None:
    launcher = FakeLauncher()
    enable(manager, launcher)
    manager.create(agy_request())
    assert manager.agent_kind(SESSION) == "agy"

    base = Path(session_paths.sessions_root, SESSION)
    state = base / unit.AGY_STATE_DIR
    source = base / unit.AGY_SETTINGS_SOURCE
    target = state / unit.AGY_SETTINGS_TARGET
    assert json.loads(source.read_text()) == {"disableSlashCommands": True, "modelProvider": "gemini"}
    assert target.read_text() == ""
    assert source.stat().st_mode & 0o777 == target.stat().st_mode & 0o777 == 0o444
    assert (str(state), 20000) in fake_system.chowned
    assert not {str(source), str(target)} & {path for path, _ in fake_system.chowned}
    assert not (base / "home" / ".claude").exists()

    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Follow up", None)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Follow up") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert [record["text"] for record in records(context, "session.output")] == ["answer 1", "answer 2"]

    assert launcher.process is not None
    sent = launcher.process.transport.requests
    assert [m["params"]["modelId"] for m in sent if m.get("method") == "session/set_model"] == ["gemini-4-neon-high"]
    prompts = [m["params"]["prompt"][0]["text"] for m in sent if m.get("method") == "session/prompt"]
    assert prompts[0].startswith(RULES.rstrip("\n"))  # the harness reaches the program once, ahead of its first prompt
    assert prompts[1] == "Follow up"

    argv, env = launcher.calls[0]
    assert argv[:3] == ["systemd-run", "--pipe", "--wait"]
    assert argv[-4:] == [antigravity_runtime.BINARY, "acp", "--process-per-session", "--disable-telemetry"]
    assert any(record.get("tools") == len(settings.MCP_TOOLS) for record in records(context, "session.tools_ready"))
    assert env.keys() == {"PLATFORM_SESSION_TOKEN", "GEMINI_API_KEY"}
    assert env["GEMINI_API_KEY"] == env["PLATFORM_SESSION_TOKEN"]
    assert not any(env["GEMINI_API_KEY"] in value for value in argv)
    assert "--setenv=GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:7700/model/google" in argv
    assert not any(value.startswith(("--setenv=ANTHROPIC", "--setenv=CODEX_HOME")) for value in argv)
    properties = [argv[index + 1] for index, value in enumerate(argv) if value == "-p"]
    assert "IPAddressAllow=localhost" in properties
    assert f"ExecPaths={antigravity_runtime.BINARY}" in " ".join(properties)
    bind = f"{unit.agy_settings_source(SESSION)}:{unit.agy_settings_target(SESSION)}"
    assert f"BindReadOnlyPaths={bind} {unit.harness_file(SESSION)}" in properties
    launcher_argv = argv[argv.index("--") + 1 :]
    assert launcher_argv[launcher_argv.index("--session-read-only") + 1 : launcher_argv.index("--exec")] == [
        "--rw",
        f"{unit.session_dir(SESSION)}/work",
        "--rw",
        f"{unit.session_dir(SESSION)}/home",
    ]
    assert launcher_argv[launcher_argv.index("--exec") + 1] == antigravity_runtime.BINARY
    manager.stop(SESSION)
    assert state_of(context) == "stopped"


def sent_methods(launcher: FakeLauncher) -> list[str]:
    assert launcher.process is not None
    return [str(message.get("method")) for message in launcher.process.transport.requests]


def test_a_program_that_never_lists_the_platform_tools_gets_no_prompt_and_fails_the_start(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = FakeLauncher(lists=False)
    enable(manager, launcher)
    manager.tools_seconds = 0.2
    manager.create(agy_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "failed")
    assert records(context, "session.state")[-1]["reason"] == "agent_start_failed"
    assert {"code": "tools_unavailable"} in records(context, "guest.error")
    assert "session/prompt" not in sent_methods(launcher)
    assert not records(context, "session.output")


def test_a_stop_while_the_program_connects_its_tools_is_no_failure(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    launcher = FakeLauncher(lists=False)
    enable(manager, launcher)
    manager.tools_seconds = 60.0
    manager.create(agy_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: launcher.process is not None and "session/set_model" in sent_methods(launcher))
    manager.stop(SESSION)
    assert state_of(context) == "stopped"
    assert not records(context, "guest.error")
    assert "session/prompt" not in sent_methods(launcher)
    wait_for(lambda: SESSION not in manager._codex)
    # only the stop's own two calls: the worker did not also end the unit as a failed start
    assert fake_system.stopped.count(unit.UNIT_PREFIX + SESSION) == 2


def test_the_programs_permission_requests_are_decided_by_the_sessions_policy(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = FakeLauncher()
    enable(manager, launcher)
    manager.create(agy_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle" and len(records(context, "session.output")) == 1)
    protocol = manager._codex[SESSION].protocol
    assert isinstance(protocol, antigravity_runtime.AcpSession)
    work = context.state.session(SESSION).workspace  # type: ignore[union-attr]
    allowed = protocol.runtime.paths
    assert allowed("edit", f"{work}/notes.md") is True
    assert allowed("edit", f"{work}/.agents/mcp_config.json") is False
    assert allowed("edit", f"{work}/AGENTS.md") is False
    assert allowed("edit", "/etc/passwd") is False
    assert allowed("read", f"{unit.session_dir(SESSION)}/home/.gemini/settings.json") is False
    manager.stop(SESSION)


def test_a_model_the_program_does_not_list_fails_the_start_without_fallback(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    launcher = FakeLauncher(models=("gemini-4-neon-low",))
    enable(manager, launcher)
    manager.create(agy_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "failed")
    assert records(context, "session.state")[-1]["reason"] == "agent_start_failed"
    assert not records(context, "session.output")


def test_without_the_attested_capability_the_program_is_device_runtime(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(agy_request())
    assert (raised.value.code, raised.value.cause) == ("combination_unavailable", "device_runtime")
    assert state_of(context) is None


def test_a_subscription_never_starts_the_program(manager: sessions.SessionManager) -> None:
    enable(manager, FakeLauncher())
    body = agy_request(model={"access": "subscription", "model_id": "gemini-4-neon-high", "env": {}})
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(body)
    assert (raised.value.code, raised.value.cause) == ("combination_unavailable", "relay")


def test_a_capability_that_differs_from_the_attested_one_refuses_the_unit(manager: sessions.SessionManager) -> None:
    enable(manager, FakeLauncher())
    manager.agy_capability = antigravity_runtime.Capability(binary="/tmp/other")
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(agy_request())
    assert raised.value.code == "sandbox_failed"


def test_the_route_runs_the_named_program_only(
    manager: sessions.SessionManager, control_client: ControlClient, context: ControlContext
) -> None:
    enable(manager, FakeLauncher())
    reply = control_client.request(
        "POST", "/v1/sessions", agy_request(model={"access": "api_key", "model_id": None, "env": {}})
    )
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready")  # with the guest's boot key (ADR-538 P3)
    assert manager.agent_kind(SESSION) == "agy"
    again = control_client.request("POST", "/v1/sessions", {**agy_request(), "agent_program": "claude-code"})
    assert (again.status, again.json()["error"]) == (409, "id_conflict")
    # a resume or restart that leaves the program out (the guest's absent is the first program) is refused as well:
    # the session never continues on another program (ADR-1027 owner decision 6)
    missing = {key: value for key, value in agy_request().items() if key != "agent_program"}
    left_out = control_client.request("POST", "/v1/sessions", missing)
    assert (left_out.status, left_out.json()["error"]) == (409, "id_conflict")
    assert manager.agent_kind(SESSION) == "agy"
