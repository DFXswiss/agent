"""Hermetic guest lifecycle tests for the explicitly selected Codex app-server (ADR-1027; carried over from #431 by
joshuakrueger-dfx).

No provider or real executable is used: a scoped fake unit runner implements the
stdio protocol and records the closed systemd command assembled by production code. The gateway's relay upstream
(#1030) is stood in for by ``relay.relay_upstream``; without it every start is ``combination_unavailable`` ``relay``
(``test_programs.py``).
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

from agent_guest import codex_runtime, profiles, relay, sessions, toolsready
from agent_guest.codex_stdio import DEFAULT_TIMEOUT, CodexStdioSession
from agent_guest.codex_terminal import POLL_SECONDS
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_guest.sandbox import settings, unit
from agent_hub.agents import programs
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import RULES, SESSION, request

FOLLOW_UP = "01a1ee56-5e00-7008-8f1b-340691d99f08"
SPEAKER = 'agent.dfx.swiss instruction from: "Alice" (member 01a1ee56-6000-7003-8f1b-340691d99f20).'
HUB_TOOLS = programs.state_tools("codex-app-server")
"""The hub's tool lists of the program (`agent_hub.agents.programs`, rule E-76), as the runner passes them."""


def codex_request(**changes: Any) -> dict[str, Any]:
    body = request(
        agent_program="codex-app-server",
        tools=HUB_TOOLS,
        model={"access": "api_key", "model_id": "gpt-5.2-codex", "env": {}},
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


class FakeTransport:
    """Minimal deterministic app-server; every prompt receives one normalized message."""

    def __init__(self, fail_start: bool = False, on_turn: Any = None, listed: Any = None) -> None:
        self.fail_start = fail_start
        self.on_turn = on_turn
        self.listed = listed
        """The program's ``tools/list`` on the guest's MCP server while its thread starts (None: never)."""
        self.messages: list[bytes] = []
        self.requests: list[dict[str, Any]] = []
        self.read_timeouts: list[float] = []
        self.closed = False
        self.turn = 0
        self.thread = "thread-1"
        self.condition = threading.Condition()

    def write(self, data: bytes) -> None:
        request_value = json.loads(data)
        self.requests.append(request_value)
        method = request_value.get("method")
        request_id = request_value.get("id")
        answers: list[dict[str, Any]] = []
        if method == "initialize":
            answers.append({"id": request_id, "result": {}})
        elif method == "thread/start":
            if self.fail_start:
                answers.append({"id": request_id, "error": {"code": -1, "message": "no"}})
            else:
                if self.listed is not None:
                    self.listed()
                answers.append({"id": request_id, "result": {"thread": {"id": self.thread}}})
        elif method == "turn/start":
            if self.on_turn is not None:
                self.on_turn()
            self.turn += 1
            turn_id = f"turn-{self.turn}"
            answers.extend(
                (
                    {"id": request_id, "result": {"turn": {"id": turn_id}}},
                    {
                        "method": "item/agentMessage/delta",
                        "params": {"threadId": self.thread, "turnId": turn_id, "delta": f"answer {self.turn}"},
                    },
                    {
                        "method": "turn/completed",
                        "params": {"threadId": self.thread, "turn": {"id": turn_id, "status": "completed"}},
                    },
                )
            )
        with self.condition:
            self.messages.extend((json.dumps(answer) + "\n").encode() for answer in answers)
            self.condition.notify_all()

    def read(self, size: int, timeout: float) -> bytes:
        self.read_timeouts.append(timeout)
        deadline = time.monotonic() + timeout
        with self.condition:
            while not self.messages and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.condition.wait(remaining)
            if not self.messages:
                return b""
            value = self.messages.pop(0)
            assert len(value) <= size
            return value

    def close(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()


@dataclass
class FakeUnitProcess:
    transport: FakeTransport

    def poll(self) -> int | None:
        return 0 if self.transport.closed else None


@dataclass
class FakeLauncher:
    fail_start: bool = False
    on_turn: Any = None
    calls: list[tuple[list[str], dict[str, str]]] = field(default_factory=list)
    process: FakeUnitProcess | None = None
    listed: Any = None
    lists: bool = True

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> FakeUnitProcess:
        self.calls.append((list(argv), dict(env)))
        listed = self.listed if self.lists else None
        self.process = FakeUnitProcess(FakeTransport(self.fail_start, self.on_turn, listed))
        return self.process


def list_tools(manager: sessions.SessionManager) -> Callable[[], None]:
    """The program lists the platform tools with its run's token (what the guest's MCP server reports, HOT-09)."""

    def listed() -> None:
        session = manager.context.state.session(SESSION)
        assert session is not None
        toolsready.mark(manager.context, SESSION, len(settings.MCP_TOOLS), session.token_sha256)

    return listed


def enable(manager: sessions.SessionManager, launcher: FakeLauncher) -> None:
    manager.codex_capability = codex_runtime.Capability()
    manager.codex_launcher = launcher
    launcher.listed = list_tools(manager)


def test_normal_session_create_route_accepts_only_the_explicit_capability(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    context: ControlContext,
    session_paths: sessions.Paths,
) -> None:
    def require_authorized_turn() -> None:
        assert state_of(context) == "working"

    launcher = FakeLauncher(on_turn=require_authorized_turn)
    enable(manager, launcher)
    reply = control_client.request("POST", "/v1/sessions", codex_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready")  # with the guest's boot key (ADR-538 P3)
    assert sessions.manager(context).agent_kind(SESSION) == "codex"
    # E-62, ADR-1027: a plaintext provider key in another form than the program's own is refused and never kept
    credential = {
        "upstream_base_url": "https://api.example.test",
        "auth_header": "authorization",
        "auth_value": "Bearer test-key-not-real",
        "extra_headers": [],
        "access": "api_key",
        "models_allowed": [{"model_id": "gpt-5.2-codex", "context_window": 400000}],
    }
    provisioned = control_client.request("PUT", f"/v1/sessions/{SESSION}/credential", credential)
    assert (provisioned.status, provisioned.json()["error"]) == (400, "request_invalid")
    # the program's own direct form (owner decision of 2026-12-14) is taken - by the gateway's process only: the key
    # and the login's account never reach the program's process (its command line, its environment) or a file of the
    # session, as for the first program (`test_sessions.test_the_token_is_only_stored_as_hash`)
    direct = {
        **credential,
        "auth_value": "Bearer test-direct-key-not-real",
        "extra_headers": [{"name": "chatgpt-account-id", "value": "acct-direct-not-real"}],
        "access": "subscription",
        "wire": "openai-responses",
    }
    provisioned = control_client.request("PUT", f"/v1/sessions/{SESSION}/credential", direct)
    assert (provisioned.status, provisioned.json()) == (200, {})
    wait_for(lambda: state_of(context) == "idle")
    shown = repr(launcher.calls) + json.dumps(launcher.process.transport.requests if launcher.process else [])
    base = Path(session_paths.sessions_root, SESSION)
    files = [path for path in (*base.rglob("*"), *Path(session_paths.meta_dir).rglob("*")) if path.is_file()]
    shown += "".join(path.read_text(errors="replace") for path in files)
    for secret in ("test-key-not-real", "test-direct-key-not-real", "acct-direct-not-real"):
        assert secret not in shown
    stopped = control_client.request("POST", f"/v1/sessions/{SESSION}/control", {"action": "stop"})
    assert (stopped.status, stopped.json()) == (200, {})
    assert state_of(context) == "stopped"


def test_codex_uses_one_confined_process_and_thread_for_sequential_prompts(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: Any,
    session_paths: sessions.Paths,
) -> None:
    launcher = FakeLauncher()
    enable(manager, launcher)
    manager.create(codex_request())

    base = Path(session_paths.sessions_root, SESSION)
    state = base / unit.CODEX_STATE_DIR
    source = base / unit.CODEX_CONFIG_SOURCE
    target = state / unit.CODEX_CONFIG_TARGET
    assert source.read_text().splitlines()[0] == 'model_provider = "agent-gateway"'
    assert "PLATFORM_SESSION_TOKEN" in source.read_text()
    assert target.read_text() == ""
    assert source.is_file()
    assert not source.is_symlink()
    assert target.is_file()
    assert not target.is_symlink()
    assert stat_mode(state) == 0o700
    assert stat_mode(source) == stat_mode(target) == 0o444
    assert (str(state), 20000) in fake_system.chowned
    assert not {str(source), str(target)} & {path for path, _ in fake_system.chowned}

    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "  Follow\u0301 up  ", SPEAKER)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "  Follow\u0301 up  ") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)

    assert [record["text"] for record in records(context, "session.output")] == ["answer 1", "answer 2"]
    assert launcher.process is not None
    requests = launcher.process.transport.requests
    assert sum(value.get("method") == "thread/start" for value in requests) == 1
    assert sum(value.get("method") == "turn/start" for value in requests) == 2
    protocol = manager._codex[SESSION].protocol
    assert isinstance(protocol, CodexStdioSession)
    assert (protocol.timeout, protocol.turn_timeout) == (DEFAULT_TIMEOUT, 8 * 3600)
    # the program's output is read in short steps, so the end of the session never waits for it
    assert max(launcher.process.transport.read_timeouts) == POLL_SECONDS
    turns = [value for value in requests if value.get("method") == "turn/start"]
    assert turns[1]["params"]["input"][0]["text"] == f"Follo\u1e83 up\n\n{SPEAKER}"
    thread = next(value for value in requests if value.get("method") == "thread/start")
    assert (thread["params"]["modelProvider"], thread["params"]["approvalPolicy"], thread["params"]["sandbox"]) == (
        "agent-gateway",
        "untrusted",
        "danger-full-access",
    )
    assert thread["params"]["developerInstructions"].startswith(RULES.rstrip("\n"))

    argv, env = launcher.calls[0]
    assert argv[:3] == ["systemd-run", "--pipe", "--wait"]
    assert argv[-2:] == [codex_runtime.BINARY, "app-server"]
    assert env.keys() == {"PLATFORM_SESSION_TOKEN"}
    assert not any(env["PLATFORM_SESSION_TOKEN"] in value for value in argv)
    assert "ANTHROPIC_AUTH_TOKEN" not in " ".join(argv)
    properties = [argv[index + 1] for index, value in enumerate(argv) if value == "-p"]
    bind_config = f"{unit.codex_config_source(SESSION)}:{unit.codex_config_target(SESSION)}"
    bind_catalog = f"{unit.codex_catalog_source(SESSION)}:{unit.codex_catalog_target(SESSION)}"
    protected = " ".join(f"-{unit.session_dir(SESSION)}/work/{name}" for name in unit.CODEX_PROTECTED_NAMES)
    assert f"BindReadOnlyPaths={bind_config} {bind_catalog} {protected} {unit.harness_file(SESSION)}" in properties
    launcher_argv = argv[argv.index("--") + 1 :]
    assert launcher_argv[launcher_argv.index("--session-read-only") + 1 : launcher_argv.index("--exec")] == [
        "--rw",
        f"{unit.session_dir(SESSION)}/work",
        "--rw",
        f"{unit.session_dir(SESSION)}/home",
        "--rw",
        unit.codex_home(SESSION),
    ]
    manager.stop(SESSION)
    assert state_of(context) == "stopped"


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_codex_gets_the_catalog_of_the_hubs_model_root_owned_and_read_only(
    manager: sessions.SessionManager, fake_system: Any, session_paths: sessions.Paths
) -> None:
    enable(manager, FakeLauncher())
    manager.create(codex_request())
    base = Path(session_paths.sessions_root, SESSION)
    source = base / unit.CODEX_CATALOG_SOURCE
    target = base / unit.CODEX_STATE_DIR / unit.CODEX_CATALOG_TARGET
    assert source.read_text() == codex_runtime.catalog_text("gpt-5.2-codex")
    config = (base / unit.CODEX_CONFIG_SOURCE).read_text()
    assert config == codex_runtime.config_text(str(target), "gpt-5.2-codex")  # the bind target the program reads
    assert target.read_text() == ""
    assert not source.is_symlink()
    assert not target.is_symlink()
    assert stat_mode(source) == stat_mode(target) == 0o444
    assert not {str(source), str(target)} & {path for path, _ in fake_system.chowned}


def test_codex_decides_every_file_change_by_the_sessions_policy(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    enable(manager, FakeLauncher())
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    protocol = manager._codex[SESSION].protocol
    assert isinstance(protocol, CodexStdioSession)
    assert protocol.paths is not None
    work = f"{session_paths.sessions_root}/{SESSION}/work"
    assert protocol.paths("edit", f"{work}/notes.md") is True
    assert protocol.paths("edit", f"{work}/.git/config") is False
    assert protocol.paths("edit", f"{work}/.codex/config.toml") is False
    assert protocol.paths("edit", "/etc/passwd") is False
    manager.stop(SESSION)


def test_codex_decides_file_changes_with_the_rights_profiles_write_right(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_paths: sessions.Paths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session whose rights profile does not write files (``profiles.writes_files``) declines every file change,
    also inside the workspace - the same right as the third program's (Review 2 of #1067)."""
    enable(manager, FakeLauncher())
    manager.create(codex_request())
    monkeypatch.setattr(manager, "profile", lambda _sid: {"name": profiles.ORCHESTRATOR, "operations": []})
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    protocol = manager._codex[SESSION].protocol
    assert isinstance(protocol, CodexStdioSession)
    assert protocol.paths is not None
    assert protocol.paths("edit", f"{session_paths.sessions_root}/{SESSION}/work/notes.md") is False
    manager.stop(SESSION)


def test_codex_without_a_model_of_the_hub_gets_an_empty_catalog_its_configuration_does_not_name(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    enable(manager, FakeLauncher())
    manager.create(codex_request(model={"access": "api_key", "model_id": None, "env": {}}))
    base = Path(session_paths.sessions_root, SESSION)
    assert (base / unit.CODEX_CATALOG_SOURCE).read_text() == '{"models": []}\n'
    assert (base / unit.CODEX_CONFIG_SOURCE).read_text() == codex_runtime.config_text()
    assert "model_catalog_json" not in (base / unit.CODEX_CONFIG_SOURCE).read_text()


def test_codex_is_disabled_without_the_attested_build_capability(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(codex_request())
    assert (raised.value.code, raised.value.cause) == ("combination_unavailable", "device_runtime")
    assert state_of(context) is None  # nothing created, nothing else runs instead


def test_a_capability_lost_after_the_check_fails_the_sandbox(manager: sessions.SessionManager) -> None:
    enable(manager, FakeLauncher())
    checked = manager._check

    def check_then_lose(data: Any) -> None:
        checked(data)
        manager.codex_capability = None

    manager._check = check_then_lose  # type: ignore[method-assign]
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(codex_request())
    assert raised.value.code == "sandbox_failed"


@pytest.mark.parametrize(
    ("change", "code", "cause"),
    [
        ({"agent_program": "other"}, "request_invalid", None),
        ({"depth": 1}, "request_invalid", None),
        (
            {"model": {"access": "api_key", "model_id": "gpt-5.2-codex", "env": {"ANTHROPIC_MODEL": "x"}}},
            "request_invalid",
            None,
        ),
    ],
)
def test_codex_rejects_untrusted_selection_and_unsupported_session_shapes(
    manager: sessions.SessionManager, change: dict[str, Any], code: str, cause: str | None
) -> None:
    enable(manager, FakeLauncher())
    body = codex_request(**change)
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(body)
    assert (raised.value.code, raised.value.cause) == (code, cause)


def test_codex_startup_failure_ends_the_session_and_stops_the_unit(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    launcher = FakeLauncher(fail_start=True)
    enable(manager, launcher)
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "failed")
    assert records(context, "session.state")[-1]["reason"] == "agent_start_failed"
    wait_for(lambda: unit.UNIT_PREFIX + SESSION in fake_system.stopped)


def test_codex_config_creation_failure_rolls_back_before_start(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: Any,
    session_paths: sessions.Paths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_launcher = FakeLauncher()
    enable(manager, codex_launcher)
    real_write_text = Path.write_text

    def fail_source(path: Path, text: str, *args: Any, **kwargs: Any) -> int:
        if path.name == unit.CODEX_CONFIG_SOURCE:
            raise OSError("read-only file system")
        return real_write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_source)
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(codex_request())
    assert raised.value.code == "sandbox_failed"
    assert state_of(context) == "failed"
    assert fake_system.removed == [unit.user_name(SESSION)]
    assert not Path(session_paths.sessions_root, SESSION).exists()
    assert codex_launcher.calls == []


def test_capability_is_loaded_only_from_the_exact_manifest(tmp_path: Path) -> None:
    build = tmp_path / "build.json"
    build.write_text("{}")
    assert codex_runtime.load_capability(str(build)) is None
    build.write_text(
        json.dumps(
            {
                codex_runtime.MANIFEST_KEY: {
                    "capability": codex_runtime.CAPABILITY,
                    "sha256": codex_runtime.SHA256,
                }
            }
        )
    )
    assert codex_runtime.load_capability(str(build)) == codex_runtime.Capability()
