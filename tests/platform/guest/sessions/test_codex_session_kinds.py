"""Every session kind of the first program for the second one (ADR-1027, the owner's decision of 2026-12-14): a subagent
with a rights profile, the thread recorded as the session's conversation, a resume and a restore on that thread with
the session notice, and the claimed main orchestrator's reload with its second MCP server (``agent_guest.sessions``).

The fake program answers ``thread/start`` with a new thread and ``thread/resume`` with the thread it was asked for;
nothing real runs (``test_codex_lifecycle.py`` holds the rest of the program's life)."""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts, orchestrator, relay, sessions
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_guest.sandbox import unit
from tests.platform.guest.sessions.conftest import SESSION
from tests.platform.guest.sessions.test_codex_lifecycle import (
    FOLLOW_UP,
    FakeTransport,
    codex_request,
    enable,
    records,
    state_of,
    wait_for,
)

THREAD = "019b1e2a-7c00-7000-8000-00000000c0de"
PARENT = "01a1ee56-5e00-7001-8f1b-340691d99f01"
REVIEW = {"name": "review", "operations": ["github.comment"], "reads": "task"}
SENTENCE = "Your orchestrator tools are ready."


@pytest.fixture(autouse=True)
def relay_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same stand-in for the gateway's relay upstream as the lifecycle tests'."""
    monkeypatch.setattr(relay, "relay_upstream", lambda: True)


class ThreadTransport(FakeTransport):
    """The lifecycle's fake program on a thread with a UUID: ``thread/start`` answers ``THREAD``, ``thread/resume`` the
    thread it names (or ``answer`` when set: a program that answers with another thread)."""

    def __init__(self, listed: Any = None, answer: str | None = None) -> None:
        super().__init__(listed=listed)
        self.answer = answer
        self.thread = THREAD

    def write(self, data: bytes) -> None:
        value = json.loads(data)
        method = value.get("method")
        if method in ("thread/start", "thread/resume"):
            self.requests.append(value)
            asked = value["params"].get("threadId", THREAD)
            self.thread = self.answer or asked
            if self.listed is not None:
                self.listed()
            self._send({"id": value["id"], "result": {"thread": {"id": self.thread}}})
            return
        if method == "turn/start":
            self.requests.append(value)
            self.turn += 1
            turn = f"turn-{self.turn}"
            self._send({"id": value["id"], "result": {"turn": {"id": turn}}})
            delta = {"threadId": self.thread, "turnId": turn, "delta": f"answer {self.turn}"}
            self._send({"method": "item/agentMessage/delta", "params": delta})
            done = {"threadId": self.thread, "turn": {"id": turn, "status": "completed"}}
            self._send({"method": "turn/completed", "params": done})
            return
        super().write(data)

    def _send(self, answer: dict[str, Any]) -> None:
        with self.condition:
            self.messages.append((json.dumps(answer) + "\n").encode())
            self.condition.notify_all()


@dataclass
class ThreadProcess:
    transport: ThreadTransport

    def poll(self) -> int | None:
        return 0 if self.transport.closed else None


@dataclass
class ThreadLauncher:
    answer: str | None = None
    listed: Any = None
    processes: list[ThreadProcess] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> ThreadProcess:
        process = ThreadProcess(ThreadTransport(self.listed, self.answer))
        self.processes.append(process)
        return process

    def requests(self, index: int = -1) -> list[dict[str, Any]]:
        return self.processes[index].transport.requests


def started(manager: sessions.SessionManager, context: ControlContext, **changes: Any) -> ThreadLauncher:
    launcher = ThreadLauncher()
    enable(manager, launcher)  # type: ignore[arg-type]
    manager.create(codex_request(**changes))
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    return launcher


def config_of(manager: sessions.SessionManager) -> dict[str, Any]:
    return tomllib.loads(Path(manager.paths.sessions_root, SESSION, unit.CODEX_CONFIG_SOURCE).read_text())


def turns(launcher: ThreadLauncher, index: int = -1) -> list[str]:
    return [
        str(value["params"]["input"][0]["text"])
        for value in launcher.requests(index)
        if value.get("method") == "turn/start"
    ]


def test_a_subagent_with_a_rights_profile_runs_and_its_thread_is_its_conversation(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context, depth=1, parent_session_id=PARENT, profile=REVIEW)
    enabled = config_of(manager)["mcp_servers"]["platform"]["enabled_tools"]
    assert "workvm_exec" not in enabled  # the profile's tools only
    assert "request_operation" in enabled
    assert "orchestrator" not in config_of(manager)["mcp_servers"]
    session = context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == THREAD
    # the states name the thread as the first program's name its conversation
    idle = [body for body in records(context, "session.state") if body["state"] == "idle"]
    assert idle[-1]["claude_session_id"] == THREAD
    assert [value["method"] for value in launcher.requests() if "method" in value][:3] == [
        "initialize",
        "initialized",
        "thread/start",
    ]
    manager.stop(SESSION)


def test_a_thread_that_is_no_uuid_is_not_recorded(manager: sessions.SessionManager, context: ControlContext) -> None:
    manager._codex_thread(SESSION, THREAD)  # no session yet: nothing to record
    assert context.state.session(SESSION) is None
    enable(manager, ThreadLauncher(answer="not-a-uuid"))  # type: ignore[arg-type]
    manager.create(codex_request())
    manager._codex_thread(SESSION, "thread-1")
    manager._codex_thread(SESSION, None)
    session = context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id is None
    manager._codex_thread(SESSION, THREAD)
    manager._codex_thread(SESSION, THREAD)  # the same again changes nothing
    session = context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == THREAD


def test_a_resume_continues_the_thread_and_the_first_prompt_carries_the_notice(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    rollout = f"sessions/2026/12/14/rollout-2026-12-14T10-00-00-{THREAD}.jsonl"
    monkeypatch.setattr(contexts, "rollout", lambda _base, thread, _uid: rollout if thread == THREAD else None)
    launcher = ThreadLauncher()
    enable(manager, launcher)  # type: ignore[arg-type]
    manager.create(codex_request(resume_claude_session_id=THREAD))
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    [resume] = [value for value in launcher.requests() if value.get("method") == "thread/resume"]
    base = Path(manager.paths.sessions_root, SESSION)
    assert resume["params"]["threadId"] == THREAD
    assert resume["params"]["path"] == f"{base}/{unit.CODEX_STATE_DIR}/{rollout}"
    assert not [value for value in launcher.requests() if value.get("method") == "thread/start"]
    [first] = turns(launcher)
    assert sessions.CONTINUED_SENTENCE in first  # the notice of a resume into a new sandbox, once
    assert first.endswith("Summarise the repository.")
    wait_for(lambda: state_of(context) == "idle")
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Next.", None)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Next.") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert turns(launcher)[1] == "Next."
    manager.stop(SESSION)


def test_a_resume_the_program_answers_with_another_thread_fails_the_start(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    enable(manager, ThreadLauncher(answer="019b1e2a-7c00-7000-8000-0000000000ff"))  # type: ignore[arg-type]
    manager.create(codex_request(resume_claude_session_id=THREAD))
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "failed")
    assert records(context, "session.state")[-1]["reason"] == "agent_start_failed"


def test_the_rollout_path_is_the_threads_file_in_the_sessions_state_directory(
    manager: sessions.SessionManager,
) -> None:
    assert manager._rollout_path(SESSION, os.getuid(), THREAD) is None  # no session directory
    base = Path(manager.paths.sessions_root, SESSION)
    day = base / unit.CODEX_STATE_DIR / "sessions" / "2026" / "12" / "14"
    day.mkdir(parents=True)
    assert manager._rollout_path(SESSION, os.getuid(), THREAD) is None
    name = f"rollout-2026-12-14T10-00-00-{THREAD}.jsonl"
    (day / name).write_text("{}\n")
    assert manager._rollout_path(SESSION, os.getuid(), THREAD) == str(day / name)


def test_the_claimed_orchestrator_runs_again_on_its_thread_with_the_second_server(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """05-runner.md section 17.5 for the second program: after the claim the session's unit ends and a new one runs on
    the same thread (``thread/resume``) with the server ``orchestrator`` in its configuration; the state stays
    ``idle`` and the next prompt carries the reload's sentence."""
    launcher = started(manager, context, profile={"name": "orchestrator", "operations": ["browser.open"]})
    assert "orchestrator" not in config_of(manager)["mcp_servers"]
    first = manager._codex[SESSION]
    events: list[str] = []
    monkeypatch.setattr(manager, "_emit", lambda event, _sid: events.append(event))
    states = len(records(context, "session.state"))
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    wait_for(lambda: len(launcher.processes) == 2 and manager._codex.get(SESSION) is not None)
    assert events[:2] == ["agent_ended", "agent_starting"]
    assert first.stop.is_set()
    assert fake_system.stopped.count(unit.UNIT_PREFIX + SESSION) == 1
    wait_for(lambda: any(value.get("method") == "thread/resume" for value in launcher.requests()))
    [resume] = [value for value in launcher.requests() if value.get("method") == "thread/resume"]
    assert resume["params"]["threadId"] == THREAD
    servers = config_of(manager)["mcp_servers"]
    assert set(servers) == {"platform", "orchestrator"}
    assert "get_usage" not in servers["platform"]["enabled_tools"]  # still the orchestrator profile's tools
    assert state_of(context) == "idle"
    assert len(records(context, "session.state")) == states  # nothing journaled for the reload
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Go on.", None)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Go on.") is True
    wait_for(lambda: len(turns(launcher)) == 1)
    assert SENTENCE in turns(launcher)[0]
    manager.stop(SESSION)


def test_a_launch_while_the_session_is_the_claimed_orchestrator_carries_the_second_server(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resume after a pause in this VM (``orchestrator.launch_configs``) gets the server without a reload."""
    monkeypatch.setattr(orchestrator, "launch_configs", lambda _context, sid: (orchestrator.MCP_CONFIG,))
    started(manager, context)
    assert set(config_of(manager)["mcp_servers"]) == {"platform", "orchestrator"}
    manager.stop(SESSION)


def test_a_reload_of_the_second_program_needs_an_idle_session_with_a_thread(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    enable(manager, ThreadLauncher(answer="not-a-uuid"))  # type: ignore[arg-type]
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False  # no session
    manager.create(codex_request())
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False  # not started, no worker
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False  # no thread recorded
    manager._codex_thread(SESSION, THREAD)
    manager._stopping.add(SESSION)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False  # being stopped
    manager._stopping.discard(SESSION)
    manager.stop(SESSION)


def test_a_reload_whose_session_ended_meanwhile_starts_nothing(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = started(manager, context)
    real_stop_unit = manager.system.stop_unit

    def stop_and_end(name: str) -> None:
        real_stop_unit(name)
        session = context.state.session(SESSION)
        assert session is not None
        manager._transition(session, "stopped")

    monkeypatch.setattr(manager.system, "stop_unit", stop_and_end)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    assert len(launcher.processes) == 1


def test_a_reload_whose_launch_fails_fails_the_session(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(manager, context)

    def broken(_session_id: str, _start: Any) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(manager, "_write_codex_config", broken)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    assert state_of(context) == "failed"
    assert records(context, "session.state")[-1]["reason"] == "sandbox_failed"


def test_a_worker_told_to_stop_leaves_the_unit_to_the_one_that_stopped_it(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    started(manager, context)
    running = manager._codex[SESSION]
    running.stop.set()
    manager._finish_codex_worker(SESSION, running, failed=True)
    assert unit.UNIT_PREFIX + SESSION not in fake_system.stopped
    assert state_of(context) == "idle"  # a stopped worker's end is no exit of the agent
