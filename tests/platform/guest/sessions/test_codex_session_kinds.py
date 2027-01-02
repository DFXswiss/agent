"""Every session kind of the first program for the second one (ADR-1027, the owner's decision of 2026-12-14): a subagent
with a rights profile, the thread recorded as the session's conversation, a resume and a restore on that thread with
the session notice, and the claimed main orchestrator's reload with its second MCP server (``agent_guest.sessions``).

The fake program answers ``thread/start`` with a new thread and ``thread/resume`` with the thread it was asked for;
nothing real runs (``test_codex_lifecycle.py`` holds the rest of the program's life)."""

from __future__ import annotations

import collections
import errno
import json
import os
import queue
import subprocess
import threading
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import bundles, contexts, files, harness, orchestrator, relay, sessions, turn_rules
from agent_guest import prompts as guest_prompts
from agent_guest.codex_terminal import Typed
from agent_guest.control import ControlContext
from agent_guest.orchestrator import Orchestrator
from agent_guest.policy import BLOCK_REASON
from agent_guest.prompts import PromptRegistry, withdraw
from agent_guest.sandbox import unit
from agent_guest.state import Session
from agent_guest.transcript import Record
from tests.platform.guest.orchestrator.conftest import PAIRING_ID, FakeTool
from tests.platform.guest.sessions.conftest import LIMITS, SESSION, request
from tests.platform.guest.sessions.test_codex_lifecycle import (
    FOLLOW_UP,
    FakeTransport,
    codex_request,
    records,
    state_of,
    wait_for,
)
from tests.platform.guest.sessions.test_codex_lifecycle import enable as enable_program
from tests.platform.guest.sessions.test_restart import restarted as restarted_manager

THREAD = "019b1e2a-7c00-7000-8000-00000000c0de"
RENEWED = "019b1e2a-7c00-7000-8000-00000000c0df"
"""The thread a later process of the fake program starts."""
STATE = {"pairing_id": PAIRING_ID, "files": {"state.json": "e30"}}
PARENT = "01a1ee56-5e00-7001-8f1b-340691d99f01"
REVIEW = {"name": "review", "operations": ["github.comment"], "reads": "task"}
SENTENCE = "Your orchestrator tools are ready."
HANDED = "01a1ee56-5e00-7001-8f1b-340691d99f02"
QUEUED = "01a1ee56-5e00-7001-8f1b-340691d99f03"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f0f"
"""A further session, behind ``SESSION`` in the list."""


@pytest.fixture(autouse=True)
def relay_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same stand-in for the gateway's relay upstream as the lifecycle tests'."""
    monkeypatch.setattr(relay, "relay_upstream", lambda: True)


@pytest.fixture(autouse=True)
def rollouts_of_this_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake system gives the session a UID of its own but changes no owner: the fake program's files are this
    user's."""
    real = contexts.rollout
    monkeypatch.setattr(
        contexts, "rollout", lambda base, thread, _uid, *, strict=False: real(base, thread, os.getuid(), strict=strict)
    )
    opened = contexts._open_rollout
    monkeypatch.setattr(contexts, "_open_rollout", lambda base, relative, _uid: opened(base, relative, os.getuid()))


def rollout_file(home: Path, thread: str) -> Path:
    return home / "sessions/2026/12/26" / f"rollout-2026-12-26T10-00-00-{thread}.jsonl"


def had_a_turn(home: Path, thread: str, text: str = "Hello.") -> None:
    """The program writes the rollout of a thread with its first turn, never before: each prompt as a user message."""
    path = rollout_file(home, thread)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "response_item", "payload": payload}, ensure_ascii=False) + "\n")


class ThreadTransport(FakeTransport):
    """The lifecycle's fake program on a thread with a UUID: ``thread/start`` answers ``fresh``, ``thread/resume`` the
    thread it names (or ``answer`` when set: a program that answers with another thread). Like the pinned program it
    refuses to resume a thread that has had no turn: that one has no rollout in its state directory ``home``."""

    def __init__(self, home: Path, listed: Any = None, answer: str | None = None, fresh: str = THREAD) -> None:
        super().__init__(listed=listed)
        self.home = home
        self.answer = answer
        self.fresh = fresh
        self.thread = fresh

    def write(self, data: bytes) -> None:
        value = json.loads(data)
        method = value.get("method")
        if method in ("thread/start", "thread/resume"):
            self.requests.append(value)
            asked = value["params"].get("threadId", self.fresh)
            if method == "thread/resume" and not rollout_file(self.home, asked).is_file():
                refused = {"code": -32600, "message": f"no rollout found for thread id {asked}"}
                self._send({"id": value["id"], "error": refused})
                return
            self.thread = self.answer or asked
            if self.listed is not None:
                self.listed()
            self._send({"id": value["id"], "result": {"thread": {"id": self.thread}}})
            return
        if method == "turn/start":
            self.requests.append(value)
            had_a_turn(self.home, self.thread, value["params"]["input"][0]["text"])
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
    commands: list[list[str]] = field(default_factory=list)
    home: Path = field(default_factory=Path)
    """The program's state directory (``enable``)."""

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> ThreadProcess:
        fresh = RENEWED if self.processes else THREAD
        process = ThreadProcess(ThreadTransport(self.home, self.listed, self.answer, fresh))
        self.commands.append(list(argv))
        self.processes.append(process)
        return process

    def requests(self, index: int = -1) -> list[dict[str, Any]]:
        return self.processes[index].transport.requests


def enable(manager: sessions.SessionManager, launcher: ThreadLauncher) -> None:
    launcher.home = Path(manager.paths.sessions_root, SESSION, unit.CODEX_STATE_DIR)
    enable_program(manager, launcher)  # type: ignore[arg-type]


def started(manager: sessions.SessionManager, context: ControlContext, **changes: Any) -> ThreadLauncher:
    launcher = ThreadLauncher()
    enable(manager, launcher)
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
    enable(manager, ThreadLauncher(answer="not-a-uuid"))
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
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request(resume_claude_session_id=THREAD))
    had_a_turn(launcher.home, THREAD)
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    [resume] = [value for value in launcher.requests() if value.get("method") == "thread/resume"]
    assert resume["params"]["threadId"] == THREAD
    assert "path" not in resume["params"]  # the program finds the thread by its ID alone
    [initialize] = [value for value in launcher.requests() if value.get("method") == "initialize"]
    assert initialize["params"] == {
        "clientInfo": {"name": "agent-guest", "version": "1"},
        "capabilities": {"experimentalApi": True},  # what the session's terminal client needs
    }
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


def test_the_first_prompt_carries_every_text_of_a_long_notice(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """Review 2 of #2945: only the first prompt hands the notice to this program, so it carries all of its texts."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    facts = [f"- fact {i:03d} " + "f" * 90 for i in range(200)]
    manager.create(codex_request(resume_claude_session_id=THREAD, harness={"context_markdown": "\n".join(facts)}))
    had_a_turn(launcher.home, THREAD)
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    [first] = turns(launcher)
    assert first.count(harness.NOTICE_PREFIX) > 2
    assert [line for line in first.split("\n") if line.startswith("- fact ")] == facts
    assert first.endswith("\n\nSummarise the repository.")
    assert manager.take_notice(SESSION) is None
    manager.stop(SESSION)


def test_the_first_prompt_ends_when_a_fact_line_is_repeated(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #3045: a line that stands again after a very long one repeated the same text without an end."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    take, handed = sessions._take_facts, list[str | None]()

    def bounded(meta: dict[str, Any]) -> str | None:
        handed.append(take(meta) if len(handed) < 10 else None)
        return handed[-1]

    monkeypatch.setattr(sessions, "_take_facts", bounded)
    facts = ["- fact", "- " + "f" * 9000, "- fact"]
    manager.create(codex_request(resume_claude_session_id=THREAD, harness={"context_markdown": "\n".join(facts)}))
    had_a_turn(launcher.home, THREAD)
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    [first] = turns(launcher)
    assert len(handed) == 4  # three texts, then none
    assert first.split("\n").count("- fact") == 1
    assert first.endswith("\n\nSummarise the repository.")
    manager.stop(SESSION)


def test_a_resume_the_program_answers_with_another_thread_fails_the_start(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = ThreadLauncher(answer="019b1e2a-7c00-7000-8000-0000000000ff")
    enable(manager, launcher)
    manager.create(codex_request(resume_claude_session_id=THREAD))
    had_a_turn(launcher.home, THREAD)
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "failed")
    assert records(context, "session.state")[-1]["reason"] == "agent_start_failed"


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
    enable(manager, ThreadLauncher(answer="not-a-uuid"))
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


@pytest.mark.parametrize("final", ["failed", "stopped"])
def test_a_reload_whose_new_worker_ends_before_it_begins_launches_nothing(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, final: str
) -> None:
    """Review 1 of #1138: ``agent_starting`` is emitted without the lock; a ``fail_running`` (or a stop) in that
    moment ends the new worker, which leaves ``_codex`` before the reload would let it begin. The reload has done its
    part and answers ``True``; the ended worker starts no process and the session ends, not stuck."""
    launcher = started(manager, context)
    events: list[str] = []
    ended: list[sessions._CodexRunning] = []

    def emit(event: str, _sid: str) -> None:
        events.append(event)
        if event != "agent_starting":
            return
        worker = manager._codex[SESSION]
        ended.append(worker)
        if final == "failed":
            assert manager.fail_running(SESSION, "hook_unavailable") is True
        else:
            manager.stop(SESSION)
        assert worker.thread is not None
        worker.thread.join(5)
        assert not worker.thread.is_alive()
        assert SESSION not in manager._codex  # the worker removed itself before the reload's last lock section

    monkeypatch.setattr(manager, "_emit", emit)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    [worker] = ended
    assert worker.stop.is_set()
    assert worker.unit_process is None  # it never launched its process
    assert len(launcher.processes) == 1  # only the first worker's
    assert SESSION not in manager._codex
    assert events[:2] == ["agent_ended", "agent_starting"]
    assert state_of(context) == final
    if final == "failed":
        assert records(context, "session.state")[-1]["reason"] == "hook_unavailable"


class NoTurn:
    """A protocol that must not run a turn (the prompt belongs to another worker)."""

    def __init__(self) -> None:
        self.turns: list[str] = []

    def turn(self, prompt_id: str, _text: str) -> Any:
        self.turns.append(prompt_id)
        raise AssertionError("a stopped worker ran a turn")


def test_a_prompt_that_meets_a_stopped_worker_goes_to_the_current_one(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """Review 2 of #1072: a worker that a reload told to stop checks that and accepts a prompt under the lock; the
    prompt it took is run by the session's current worker - no turn on the torn-down protocol, no failed session."""
    launcher = started(manager, context)
    current = manager._codex[SESSION]
    stale = sessions._CodexRunning(current.start, [], {})
    stale.stop.set()
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Late.", None)
    spy = NoTurn()
    manager._codex_turn(SESSION, spy, (FOLLOW_UP, "Late."), stale)  # type: ignore[arg-type]
    assert spy.turns == []
    assert state_of(context) != "failed"
    wait_for(lambda: "Late." in turns(launcher))  # the current worker ran it
    wait_for(lambda: state_of(context) == "idle")
    manager.stop(SESSION)


def test_the_hand_over_keeps_every_prompt_once(manager: sessions.SessionManager) -> None:
    enable(manager, ThreadLauncher())
    manager.create(codex_request())
    start = manager._starts[SESSION]
    first, second = sessions._CodexRunning(start, [], {}), sessions._CodexRunning(start, [], {})
    prompt = (FOLLOW_UP, "Once.")
    manager._codex[SESSION] = first
    manager._hand_over(SESSION, prompt, first)  # the stopped worker is still the session's: kept for the next
    assert first.handed == [prompt]
    manager._hand_over(SESSION, prompt, second)  # another one's prompt goes to the current worker's queue ...
    manager._hand_over(SESSION, prompt, second)  # ... once
    assert first.prompts.qsize() == 1
    assert FOLLOW_UP in first.queued
    del manager._codex[SESSION]
    manager._hand_over(SESSION, prompt, second)  # no current worker yet: kept
    assert second.handed == [prompt]


def test_a_reload_hands_the_old_workers_prompts_to_the_new_one(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """A prompt the old worker had not taken yet and one it handed back after its stop both run on the new worker,
    in that order of hand-over, the first with the reload's notice."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")
    manager._codex_thread(SESSION, THREAD)
    old = sessions._CodexRunning(manager._starts[SESSION], [], {})
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION, HANDED, "Handed.", None)
    registry.register(SESSION, QUEUED, "Queued.", None)
    old.handed.append((HANDED, "Handed."))
    old.prompts.put((QUEUED, "Queued."))
    manager._codex[SESSION] = old
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert old.stop.is_set()
    assert old.handed == []
    wait_for(lambda: bool(launcher.processes) and len(turns(launcher)) == 2)
    handed, queued = turns(launcher)
    assert SENTENCE in handed
    assert handed.endswith("Handed.")
    assert queued == "Queued."
    wait_for(lambda: state_of(context) == "idle")
    manager.stop(SESSION)


def test_a_prompt_the_stopped_worker_had_taken_runs_before_the_drained_ones(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1138: the old worker took the first of three waiting prompts, then the reload stopped it and
    drained the other two; the worker hands its prompt back while the reload ends the unit. The new worker runs them
    in the order they were queued, the first with the reload's notice."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")
    manager._codex_thread(SESSION, THREAD)
    old = sessions._CodexRunning(manager._starts[SESSION], [], {})
    registry = PromptRegistry(context.journal, context.state)
    taken, second, third = (FOLLOW_UP, "Taken."), (QUEUED, "Second."), (HANDED, "Third.")
    for prompt_id, text in (taken, second, third):
        registry.register(SESSION, prompt_id, text, None)
    old.prompts.put(second)
    old.prompts.put(third)
    manager._codex[SESSION] = old
    real_stop_unit = manager.system.stop_unit
    spy = NoTurn()

    def hand_back_then_stop(name: str) -> None:
        manager._codex_turn(SESSION, spy, taken, old)  # type: ignore[arg-type]
        real_stop_unit(name)

    monkeypatch.setattr(manager.system, "stop_unit", hand_back_then_stop)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert spy.turns == []
    wait_for(lambda: bool(launcher.processes) and len(turns(launcher)) == 3)
    first, *rest = turns(launcher)
    assert SENTENCE in first
    assert first.endswith("Taken.")
    assert rest == ["Second.", "Third."]
    wait_for(lambda: state_of(context) == "idle")
    manager.stop(SESSION)


def register(context: ControlContext, *prompts: tuple[str, str]) -> None:
    registry = PromptRegistry(context.journal, context.state)
    for prompt_id, text in prompts:
        registry.register(SESSION, prompt_id, text, None)


def test_a_prompt_that_comes_during_a_reload_runs_on_the_next_worker(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2811: between the old worker's end and the new one's start the session has no worker; a prompt of
    that moment waits behind the ones the old worker left, and one that is submitted again runs once."""
    launcher = started(manager, context)
    old = manager._codex[SESSION]
    taken, drained, during = (HANDED, "Taken."), (QUEUED, "Drained."), (FOLLOW_UP, "During.")
    register(context, taken, drained, during)
    real_stop_unit = manager.system.stop_unit
    spy = NoTurn()

    def submit_then_stop(name: str) -> None:
        assert SESSION not in manager._codex
        old.handed.append(drained)  # as the drain leaves it
        assert manager.submit_codex(SESSION, *during) is True
        manager._codex_turn(SESSION, spy, taken, old)  # type: ignore[arg-type]
        for again in (during, taken, drained):
            assert manager.submit_codex(SESSION, *again) is True
        real_stop_unit(name)

    monkeypatch.setattr(manager.system, "stop_unit", submit_then_stop)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    monkeypatch.setattr(manager.system, "stop_unit", real_stop_unit)
    assert manager._reloading == {}
    wait_for(lambda: len(launcher.processes) == 2 and len(turns(launcher)) == 3)
    first, *rest = turns(launcher)
    assert SENTENCE in first
    assert first.endswith("Taken.")
    assert rest == ["Drained.", "During."]
    wait_for(lambda: len(records(context, "session.output")) == 4 and state_of(context) == "idle")
    assert len(turns(launcher)) == 3
    assert spy.turns == []
    manager.stop(SESSION)


@pytest.mark.parametrize("end", ["stopped", "failed", "raised"])
def test_a_reload_without_a_next_worker_takes_no_more_prompts(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """A stop during the reload, a launch that fails and a unit that cannot be stopped: a prompt that came before ends
    with the session, a later one is refused, and neither runs."""
    launcher = started(manager, context)
    before = len(turns(launcher))
    register(context, (HANDED, "Early."), (FOLLOW_UP, "Late."))
    real_stop_unit = manager.system.stop_unit

    def refused() -> None:
        with pytest.raises(sessions.SessionError) as raised:
            manager.submit_codex(SESSION, FOLLOW_UP, "Late.")
        assert raised.value.code == "state_conflict"

    def end_meanwhile(name: str) -> None:
        monkeypatch.setattr(manager.system, "stop_unit", real_stop_unit)
        assert manager.submit_codex(SESSION, HANDED, "Early.") is True
        if end == "raised":
            raise OSError("no process")
        if end == "stopped":
            manager._stopping.add(SESSION)
            refused()  # the stop has begun, the session's state still says `idle` (a suspend)
            manager._stopping.discard(SESSION)
            manager.stop(SESSION)
        real_stop_unit(name)

    def broken(_session_id: str, _start: Any) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(manager.system, "stop_unit", end_meanwhile)
    monkeypatch.setattr(manager, "_write_codex_config", broken)
    if end == "raised":
        with pytest.raises(OSError, match="no process"):
            manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE)
        assert failures(context) == ["agent_exited"]
    else:
        assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    assert state_of(context) == ("stopped" if end == "stopped" else "failed")
    assert manager._reloading == {}
    refused()
    assert len(launcher.processes) == 1
    assert len(turns(launcher)) == before


def failures(context: ControlContext) -> list[Any]:
    return [record.get("reason") for record in records(context, "session.state") if record["state"] == "failed"]


def set_state(context: ControlContext, state: str) -> None:
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(replace(session, state=state))


@pytest.mark.parametrize("end", ["turned", "unwritten", "closing"])
def test_a_reload_that_leaves_no_worker_ends_the_session(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """`test_reload.test_a_replacement_that_ends_without_a_next_run_leaves_no_running_session` has the same for the
    first program: ``agent_exited``, but at the end of the control process the next one finds the session."""
    launcher = started(manager, context)
    events: list[str] = []
    real_stop_unit = manager.system.stop_unit

    def meanwhile(name: str) -> None:
        monkeypatch.setattr(manager.system, "stop_unit", real_stop_unit)
        if end == "turned":
            set_state(context, "working")
        if end == "closing":
            manager._closed.set()
            raise OSError("read-only file system")
        real_stop_unit(name)

    def unwritten(_session_id: str, _sentence: str) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(manager.system, "stop_unit", meanwhile)
    monkeypatch.setattr(manager, "_emit", lambda event, _sid: events.append(event))
    if end == "turned":
        assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    else:
        monkeypatch.setattr(manager, "_add_notice", unwritten)
        with pytest.raises(OSError, match="read-only"):
            manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE)
    manager._closed.clear()  # the fixture closes the manager itself
    assert (manager._reloading, manager._codex) == ({}, {})
    assert len(launcher.processes) == 1
    if end == "closing":
        assert (state_of(context), failures(context), events) == ("idle", [], [])
    else:
        assert (state_of(context), failures(context)) == ("failed", ["agent_exited"])
        assert events == ["agent_ended", "agent_ended"]


class SteppedLock:
    """The mutex of a ``SteppedQueue``: after each release it runs the queue's ``step``."""

    def __init__(self, step: Callable[[], None]) -> None:
        self._lock = threading.Lock()
        self._step = step

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._lock.release()
        self._step()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()


class SteppedQueue(queue.Queue[tuple[str, str] | Typed | None]):
    """A queue whose first release of its mutex once ``armed`` lets the old worker's ``get`` take what is at the head
    then (``taken``): the moment between two steps of a drain that would take the prompts one at a time."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.taken: list[tuple[str, str] | Typed | None] = []
        self.mutex = cast(Any, SteppedLock(self._step))
        self.not_empty = threading.Condition(self.mutex)
        self.not_full = threading.Condition(self.mutex)
        self.all_tasks_done = threading.Condition(self.mutex)

    def _step(self) -> None:
        if self.armed:
            self.armed = False
            self.taken.append(self.get(block=False))


def test_the_old_workers_get_during_the_drain_takes_the_end_mark_and_the_order_stays(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1138 at d882cd2a: the old worker's ``get`` holds no lock of the manager, so it may take from the
    queue the moment the drain lets go of the queue's mutex. The drain takes every waiting prompt and puts the end mark
    in one step: that ``get`` takes the end mark, and the new worker runs the three prompts in their order. A drain of
    one prompt per step would let the worker take the second one, hand it back first, and run it before the first."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")
    manager._codex_thread(SESSION, THREAD)
    steps = SteppedQueue()
    old = sessions._CodexRunning(manager._starts[SESSION], [], {}, prompts=steps)
    registry = PromptRegistry(context.journal, context.state)
    prompts = [(FOLLOW_UP, "First."), (QUEUED, "Second."), (HANDED, "Third.")]
    for prompt in prompts:
        registry.register(SESSION, prompt[0], prompt[1], None)
        old.queued.add(prompt[0])
        steps.put(prompt)
    manager._codex[SESSION] = old
    real_stop_unit = manager.system.stop_unit
    spy = NoTurn()

    def hand_back_then_stop(name: str) -> None:
        # the old worker hands back a prompt it took (`_codex_turn` sees its stop), as its loop would
        for taken in [prompt for prompt in steps.taken if isinstance(prompt, tuple)]:
            manager._codex_turn(SESSION, spy, taken, old)  # type: ignore[arg-type]
        real_stop_unit(name)

    monkeypatch.setattr(manager.system, "stop_unit", hand_back_then_stop)
    steps.armed = True
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert steps.taken == [None]  # the end mark: the old worker ends, every prompt went to the drain
    assert spy.turns == []
    wait_for(lambda: bool(launcher.processes) and len(turns(launcher)) == 3)
    first, *rest = turns(launcher)
    assert SENTENCE in first
    assert first.endswith("First.")
    assert rest == ["Second.", "Third."]
    wait_for(lambda: state_of(context) == "idle")
    manager.stop(SESSION)


def test_a_prompt_handed_back_to_a_running_new_worker_goes_in_front_of_its_queue(
    manager: sessions.SessionManager,
) -> None:
    """Review 2 of #1138: a hand-over after the reload moved the drained prompts to the new worker puts the prompt
    the old worker had taken in front of them."""
    enable(manager, ThreadLauncher())
    manager.create(codex_request())
    start = manager._starts[SESSION]
    old, new = sessions._CodexRunning(start, [], {}), sessions._CodexRunning(start, [], {})
    new.queued.add(QUEUED)
    new.prompts.put((QUEUED, "Drained."))
    manager._codex[SESSION] = new
    manager._hand_over(SESSION, (FOLLOW_UP, "Taken."), old)
    assert [new.prompts.get_nowait(), new.prompts.get_nowait()] == [(FOLLOW_UP, "Taken."), (QUEUED, "Drained.")]
    assert new.prompts.unfinished_tasks == 2  # counted as `put` counts
    old.handed.append((QUEUED, "Drained."))
    del manager._codex[SESSION]
    manager._hand_over(SESSION, (FOLLOW_UP, "Taken."), old)  # no new worker yet: in front of the drained ones
    assert old.handed == [(FOLLOW_UP, "Taken."), (QUEUED, "Drained.")]


def test_a_worker_checks_its_stop_and_accepts_a_prompt_under_the_lock(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1072/#1138: another thread cannot take the lock while the worker decides on a prompt, so a reload
    either sees the session ``working`` or has told the worker to stop before."""
    started(manager, context)
    held: list[bool] = []
    decide = PromptRegistry.decide

    def watched(registry: PromptRegistry, session_id: str, text: str, **given: Any) -> Any:
        def try_lock() -> None:
            free = manager._lock.acquire(blocking=False)
            if free:
                manager._lock.release()
            held.append(not free)

        probe = threading.Thread(target=try_lock)
        probe.start()
        probe.join()
        return decide(registry, session_id, text, **given)

    monkeypatch.setattr(PromptRegistry, "decide", watched)
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Now.", None)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Now.") is True
    wait_for(lambda: held == [True])
    wait_for(lambda: state_of(context) == "idle")
    manager.stop(SESSION)


def test_a_reload_hands_over_only_prompts_never_the_old_workers_end_mark(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """The old queue may already hold the end mark ``None`` (a stop put it there): the drain hands over the prompt
    behind it and leaves the mark, so the new worker runs that prompt and keeps running."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")
    manager._codex_thread(SESSION, THREAD)
    old = sessions._CodexRunning(manager._starts[SESSION], [], {})
    PromptRegistry(context.journal, context.state).register(SESSION, QUEUED, "Queued.", None)
    old.prompts.put(None)
    old.prompts.put((QUEUED, "Queued."))
    manager._codex[SESSION] = old
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert old.handed == []
    wait_for(lambda: bool(launcher.processes) and len(turns(launcher)) == 1)
    wait_for(lambda: state_of(context) == "idle")
    (queued,) = turns(launcher)
    assert SENTENCE in queued
    assert queued.endswith("Queued.")
    current = manager._codex[SESSION]
    assert current is not old
    assert current.thread is not None
    assert current.thread.is_alive()
    manager.stop(SESSION)


def queue_notices(manager: sessions.SessionManager, context: ControlContext, *waiting: tuple[str, str, bool]) -> None:
    """Registered prompts ``(prompt_id, text, shared)`` that wait together: the worker decides on none before all of
    them are queued, as it needs the same lock."""
    registry = PromptRegistry(context.journal, context.state)
    with manager._lock:
        for prompt_id, text, shared in waiting:
            registry.register(SESSION, prompt_id, text, None)
            assert manager.submit_codex(SESSION, prompt_id, text, shared) is True


def accepted_prompts(context: ControlContext) -> list[str]:
    return [body["prompt_id"] for body in records(context, "session.state") if body["state"] == "prompt_accepted"]


def written(context: ControlContext, *notices: tuple[str, str]) -> str:
    """The common text the guest writes for these notices ``(prompt_id, text)``."""
    return guest_prompts.joined(context.journal, SESSION, notices)


def test_notices_that_wait_together_run_in_one_turn(manager: sessions.SessionManager, context: ControlContext) -> None:
    """ADR-5761 for a piped program: one turn with every notice, each accepted with its own ID, once and in order."""
    launcher = started(manager, context)
    before, known = len(turns(launcher)), accepted_prompts(context)
    queue_notices(manager, context, (FOLLOW_UP, "One.", True), (HANDED, "Two.", True), (QUEUED, "Three.", True))
    wait_for(lambda: len(turns(launcher)) > before and state_of(context) == "idle")
    common = written(context, (FOLLOW_UP, "One."), (HANDED, "Two."), (QUEUED, "Three."))
    assert turns(launcher)[before:] == [common]
    assert accepted_prompts(context) == [*known, FOLLOW_UP, HANDED, QUEUED]
    worker = manager._codex[SESSION]
    wait_for(lambda: worker.prompts.empty() and not worker.queued and not worker.shared)
    queue_notices(manager, context, (OTHER, "Alone.", True))  # a later one comes with the next turn, as it is
    wait_for(lambda: len(turns(launcher)) == before + 2 and state_of(context) == "idle")
    assert turns(launcher)[-1] == "Alone."
    manager.stop(SESSION)


def test_an_instruction_between_two_notices_keeps_its_place_and_its_turn(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context)
    before, known = len(turns(launcher)), accepted_prompts(context)
    queue_notices(
        manager,
        context,
        (FOLLOW_UP, "One.", True),
        (HANDED, "Please stop.", False),
        (QUEUED, "Two.", True),
        (OTHER, "Three.", True),
    )
    wait_for(lambda: len(turns(launcher)) == before + 3 and state_of(context) == "idle")
    common = written(context, (QUEUED, "Two."), (OTHER, "Three."))
    assert turns(launcher)[before:] == ["One.", "Please stop.", common]
    assert accepted_prompts(context) == [*known, FOLLOW_UP, HANDED, QUEUED, OTHER]
    manager.stop(SESSION)


def test_a_withdrawn_notice_is_left_out_of_the_turn(manager: sessions.SessionManager, context: ControlContext) -> None:
    launcher = started(manager, context)
    before = len(turns(launcher))
    with manager._lock:
        queue_notices(manager, context, (FOLLOW_UP, "One.", True), (HANDED, "Gone.", True), (QUEUED, "Two.", True))
        with context.journal.transaction() as db:
            assert withdraw(db, SESSION, HANDED) is True
    wait_for(lambda: len(turns(launcher)) > before and state_of(context) == "idle")
    assert turns(launcher)[before:] == [written(context, (FOLLOW_UP, "One."), (QUEUED, "Two."))]
    manager.stop(SESSION)


def test_the_terminal_runs_what_only_begins_like_a_common_text(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """Review 2 of #5761 at 7bc66b01: red before, the terminal refused every text that begins with the head line, in a
    session without a single notice. Only an exact copy of a text the guest wrote is refused."""
    launcher = started(manager, context)
    before = len(turns(launcher))
    answers: list[Any] = []
    genuine = [bundles.HEAD.partition(" (")[0].format(count=2) + "\nWhat is this?", bundles.text(["One.", "Two."])]
    for number, text in enumerate(genuine, start=1):
        assert manager._queue_typed(manager._codex[SESSION], Typed("prompt", text, answers.append))
        wait_for(lambda ran=number: len(turns(launcher)) == before + ran and state_of(context) == "idle")
    common = written(context, (FOLLOW_UP, "One."), (QUEUED, "Two."))
    answers.clear()
    assert manager._queue_typed(manager._codex[SESSION], Typed("prompt", common, answers.append))
    wait_for(lambda: answers == [BLOCK_REASON])  # the reason of the first program's hook, not `BUSY`
    assert turns(launcher)[before:] == genuine
    edited = f"{common}\nWhat does the second one mean?"
    assert manager._queue_typed(manager._codex[SESSION], Typed("prompt", edited, answers.append))
    wait_for(lambda: turns(launcher)[before:] == [*genuine, edited] and state_of(context) == "idle")
    manager.stop(SESSION)


class ReadQueue(collections.deque[tuple[str, str]]):
    """A queue that counts the entries read from it."""

    read = 0

    def __iter__(self) -> Iterator[tuple[str, str]]:
        for item in super().__iter__():
            self.read += 1
            yield item


@pytest.mark.parametrize("withdrawn", [False, True])
def test_no_more_prompts_are_looked_at_than_one_turn_takes(
    manager: sessions.SessionManager, monkeypatch: pytest.MonkeyPatch, withdrawn: bool
) -> None:
    """Review 2 of #5761 at 570c4e3c, finding 3, for a piped program. Red before: the whole queue was copied under the
    lock, and a notice withdrawn meanwhile did not count."""
    enable(manager, ThreadLauncher())
    manager.create(codex_request())
    running = sessions._CodexRunning(manager._starts[SESSION], [], {})
    ids = [f"01a1ee56-5e00-7007-8f1b-340691d9a{number:03x}" for number in range(bundles.MEMBERS * 4)]
    running.shared.update(ids)
    waiting = ReadQueue((prompt_id, "Look.") for prompt_id in ids[1:])
    monkeypatch.setattr(running.prompts, "queue", waiting)
    looked: list[str] = []

    def waits(_journal: Any, _session_id: str, prompt_id: str) -> bool:
        looked.append(prompt_id)
        return not withdrawn

    monkeypatch.setattr(guest_prompts, "waits", waits)
    together = manager._together(SESSION, (ids[0], "Look."), running)
    assert [prompt_id for prompt_id, _text in together] == ids[: 1 if withdrawn else bundles.MEMBERS]
    assert looked == ids[1 : bundles.MEMBERS]
    assert waiting.read == bundles.MEMBERS - 1


def test_notices_still_share_a_turn_after_a_reload(manager: sessions.SessionManager, context: ControlContext) -> None:
    """A reload hands the waiting notices to the new worker, which knows that they may share a turn."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")
    manager._codex_thread(SESSION, THREAD)
    old = sessions._CodexRunning(manager._starts[SESSION], [], {})
    for prompt_id, text in ((FOLLOW_UP, "One."), (QUEUED, "Two.")):
        PromptRegistry(context.journal, context.state).register(SESSION, prompt_id, text, None)
        old.prompts.put((prompt_id, text))
        old.queued.add(prompt_id)
        old.shared.add(prompt_id)
    manager._codex[SESSION] = old
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    wait_for(lambda: bool(launcher.processes) and len(turns(launcher)) == 1)
    wait_for(lambda: state_of(context) == "idle")
    (together,) = turns(launcher)
    assert together.endswith(written(context, (FOLLOW_UP, "One."), (QUEUED, "Two.")))
    assert accepted_prompts(context)[-2:] == [FOLLOW_UP, QUEUED]
    manager.stop(SESSION)


def test_a_reload_refuses_while_a_prompt_is_accepted(manager: sessions.SessionManager, context: ControlContext) -> None:
    """The acceptance makes the session ``working`` under the lock: a reload in that moment refuses."""
    started(manager, context)
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Now.", None)
    with manager._lock:
        accepted, _speaker = PromptRegistry(context.journal, context.state).decide(SESSION, "Now.")
        assert accepted
        assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    manager.stop(SESSION)


def test_a_worker_told_to_stop_leaves_the_unit_to_the_one_that_stopped_it(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    started(manager, context)
    running = manager._codex[SESSION]
    running.stop.set()
    manager._finish_codex_worker(SESSION, running, failed=True)
    assert unit.UNIT_PREFIX + SESSION not in fake_system.stopped
    assert state_of(context) == "idle"  # a stopped worker's end is no exit of the agent


# -- the hosted orchestrator after a move to another VM (ADR-320 section 4) --------------------------------------------


@dataclass
class Moved:
    """A moved orchestrator: its session started without its prompt, so it waits on a thread that has had no turn; the
    real orchestrator over the real session manager with a fake agent tool, its background kept in ``pending``."""

    manager: sessions.SessionManager
    context: ControlContext
    launcher: ThreadLauncher
    pending: list[Callable[[], None]] = field(default_factory=list)
    now: float = 0.0

    def __post_init__(self) -> None:
        enable(self.manager, self.launcher)
        body = codex_request()
        body.pop("initial_prompt")
        self.manager.create(body)
        assert self.manager.start(SESSION) is True
        wait_for(lambda: state_of(self.context) == "prompt_delivering")
        self.orch = orchestrator.install(
            self.context,
            Orchestrator(
                self.context,
                FakeTool(),
                spawn=self.pending.append,
                sleep=lambda _seconds: None,
                monotonic=lambda: self.now,
            ),
        )

    def session(self) -> Session:
        found = self.context.state.session(SESSION)
        assert found is not None
        return found

    def submit(self, prompt_id: str, text: str) -> None:
        PromptRegistry(self.context.journal, self.context.state).register(SESSION, prompt_id, text, None)
        assert self.manager.submit_codex(SESSION, prompt_id, text) is True

    def held(self, waiting: int = 0) -> sessions._CodexRunning:
        """The current worker once it took a prompt and holds it, with ``waiting`` more behind it."""
        worker = self.manager._codex[SESSION]
        wait_for(lambda: worker.prompts.qsize() == waiting)
        assert len(worker.queued) == waiting + 1
        return worker


@pytest.fixture
def moved(manager: sessions.SessionManager, context: ControlContext) -> Moved:
    return Moved(manager, context, ThreadLauncher())


def test_a_moved_orchestrator_without_a_turn_runs_again_on_a_new_thread_and_keeps_its_prompts(moved: Moved) -> None:
    """The program refuses ``thread/resume`` for a thread without a rollout, so the reload after the import starts a
    new one. The prompts handed over before it wait for the new run's listing of the orchestrator's tools and run in
    their order, the first with the reload's sentence. Red before: the resume was refused, the session ``failed``."""
    launcher = moved.launcher
    assert moved.session().claude_session_id == THREAD
    before = moved.session().token_sha256
    moved.orch.import_state(SESSION, STATE)
    moved.submit(FOLLOW_UP, "Held.")
    moved.submit(QUEUED, "Queued.")
    old = moved.held(waiting=1)
    assert turns(launcher) == []
    moved.pending.pop()()  # the reload before the first turn: the held prompt keeps the session waiting
    assert old.thread is not None
    assert not old.thread.is_alive()
    wait_for(lambda: moved.session().claude_session_id == RENEWED)
    methods = [value.get("method") for value in launcher.requests()]
    assert "thread/start" in methods
    assert "thread/resume" not in methods
    assert set(config_of(moved.manager)["mcp_servers"]) == {"platform", "orchestrator"}
    assert moved.held(waiting=1) is not old
    moved.orch.tools_listed(SESSION, before)  # the run before the reload
    assert moved.orch.awaits_tools(SESSION)
    assert turns(launcher) == []
    moved.orch.tools_listed(SESSION, moved.session().token_sha256)
    wait_for(lambda: len(turns(launcher)) == 2)
    first, second = turns(launcher)
    assert orchestrator.SENTENCE in first
    assert first.endswith("Held.")
    assert second == "Queued."
    wait_for(lambda: len(records(moved.context, "session.output")) == 2 and state_of(moved.context) == "idle")
    assert turns(launcher, 0) == []
    assert records(moved.context, "session.state")[-1]["claude_session_id"] == RENEWED
    # the new thread has had a turn: the next reload continues it
    assert moved.manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    wait_for(lambda: len(launcher.processes) == 3 and bool(launcher.requests()[2:]))
    assert launcher.requests()[2]["method"] == "thread/resume"
    assert launcher.requests()[2]["params"]["threadId"] == RENEWED
    moved.manager.stop(SESSION)


def test_a_held_prompt_of_the_second_program_runs_at_the_latest_after_the_limit(moved: Moved) -> None:
    """Tools that are never listed hold a prompt as long as for the first program; the end is journaled once."""
    moved.orch.import_state(SESSION, STATE)
    moved.pending.pop()()
    moved.submit(FOLLOW_UP, "Go on.")
    moved.held()
    moved.now += moved.context.config.tools_seconds - 1
    assert moved.orch.awaits_tools(SESSION)
    assert turns(moved.launcher) == []
    moved.now += 1
    wait_for(lambda: len(turns(moved.launcher)) == 1)
    assert records(moved.context, "guest.error") == [{"code": "tools_unavailable"}]
    moved.manager.stop(SESSION)


def test_an_interrupt_and_a_stop_reach_a_session_whose_prompt_is_held(moved: Moved) -> None:
    moved.orch.import_state(SESSION, STATE)
    moved.submit(FOLLOW_UP, "Go on.")
    worker = moved.held()
    with pytest.raises(sessions.SessionError) as raised:
        moved.manager.interrupt_codex(SESSION)  # no turn runs: as for every idle session
    assert raised.value.code == "state_conflict"
    moved.manager.stop(SESSION)
    assert worker.thread is not None
    worker.thread.join(5)
    assert not worker.thread.is_alive()
    assert state_of(moved.context) == "stopped"
    assert turns(moved.launcher) == []


def test_a_program_that_ends_while_a_prompt_is_held_fails_the_session(moved: Moved) -> None:
    moved.orch.import_state(SESSION, STATE)
    moved.submit(FOLLOW_UP, "Go on.")
    moved.held().started -= sessions.START_WINDOW_SECONDS
    moved.launcher.processes[-1].transport.close()
    wait_for(lambda: state_of(moved.context) == "failed")
    assert records(moved.context, "session.state")[-1]["reason"] == "agent_exited"
    assert turns(moved.launcher) == []


def test_whether_a_thread_can_be_resumed_is_read_from_the_disk(moved: Moved, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fact outlives the control process; a directory that cannot be read never drops a conversation."""
    assert not moved.manager._codex_has_rollout(moved.session())
    top = moved.launcher.home / contexts.CODEX_TOP
    top.parent.mkdir(parents=True, exist_ok=True)
    top.write_text("")
    assert moved.manager._codex_has_rollout(moved.session())  # there, but no directory
    top.unlink()

    def unreadable(_parent: int, _name: str) -> int:
        raise OSError("input/output error")

    with monkeypatch.context() as patched:
        patched.setattr(files, "open_dir", unreadable)
        assert moved.manager._codex_has_rollout(moved.session())
    assert not moved.manager._codex_has_rollout(moved.session())
    had_a_turn(moved.launcher.home, THREAD)
    assert moved.manager._codex_has_rollout(moved.session())
    assert moved.manager._codex_has_rollout(replace(moved.session(), id=PARENT))  # no directory
    moved.manager.stop(SESSION)


@pytest.mark.parametrize("failing", ["2026", "12", "26", "file"])
def test_a_read_error_below_the_rollouts_never_replaces_a_conversation(
    moved: Moved, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """A dated directory that cannot be opened and a rollout that cannot be looked at leave open whether the thread
    had a turn: the reload resumes it. Red before: both counted as no rollout, and a new thread replaced it."""
    had_a_turn(moved.launcher.home, THREAD)
    name = rollout_file(moved.launcher.home, THREAD).name if failing == "file" else failing
    real_open, real_stat = files.open_dir, os.stat
    failed: list[str] = []

    def broken() -> OSError:
        failed.append(name)
        return OSError(errno.EIO, "input/output error")

    def open_dir(parent: int, part: str) -> int:
        if part == name:
            raise broken()
        return real_open(parent, part)

    def inspect(path: Any, *args: Any, **options: Any) -> os.stat_result:
        if path == name:
            raise broken()
        return real_stat(path, *args, **options)

    with monkeypatch.context() as patched:
        patched.setattr(files, "open_dir", open_dir)
        patched.setattr(os, "stat", inspect)
        assert moved.manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert failed == [name]
    wait_for(lambda: len(moved.launcher.processes) == 2 and bool(moved.launcher.requests()[2:]))
    request = moved.launcher.requests()[2]
    assert (request["method"], request["params"]["threadId"]) == ("thread/resume", THREAD)
    moved.manager.stop(SESSION)


def test_the_strict_search_for_a_rollout_raises_what_it_cannot_tell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What vanished is absent; a file or a link where a dated directory belongs is no answer. Without ``strict`` both
    are no rollout, as before."""
    home = tmp_path / unit.CODEX_STATE_DIR
    had_a_turn(home, RENEWED)
    top = home / contexts.CODEX_TOP
    base = os.open(tmp_path, files.DIR_FLAGS)
    uid = os.getuid()
    try:
        assert contexts.rollout(base, THREAD, uid, strict=True) is None
        assert contexts.rollout(base, RENEWED, uid, strict=True) is not None
        for blocked in (top / "2025", top / "2026/11"):
            blocked.write_text("")
            assert contexts.rollout(base, THREAD, uid) is None
            with pytest.raises(files.FilesError):
                contexts.rollout(base, THREAD, uid, strict=True)
            blocked.unlink()
        # listed, but gone when it is opened or looked at
        real = os.listdir

        def listed(directory: Any) -> list[str]:
            found = real(directory)
            return [*found, rollout_file(home, THREAD).name] if found[0].endswith(".jsonl") else [*found, "2025", "11"]

        monkeypatch.setattr(os, "listdir", listed)
        assert contexts.rollout(base, THREAD, uid, strict=True) is None
    finally:
        os.close(base)


# -- a restart of the control process -------------------------------------------------------------------------------


def restarted(manager: sessions.SessionManager, launcher: ThreadLauncher) -> sessions.SessionManager:
    """The control process stops and starts again: its workers and the program end with it, the journal stays."""
    manager.close()
    again = restarted_manager(manager)
    enable(again, launcher)
    return again


def resumed(launcher: ThreadLauncher) -> list[tuple[str, str | None]]:
    """How the newest process of the program was asked to open its conversation."""
    return [
        (str(value["method"]), value["params"].get("threadId"))
        for value in launcher.requests()
        if str(value.get("method")).startswith("thread/")
    ]


def state_records(context: ControlContext) -> list[str]:
    return [str(record["state"]) for record in records(context, "session.state")]


def test_an_idle_session_goes_on_after_a_restart_of_the_control_process(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    launcher = started(manager, context)
    before = state_records(context)
    token = context.state.session(SESSION).token_sha256  # type: ignore[union-attr]
    again = restarted(manager, launcher)
    assert state_of(context) == "idle"
    assert again.reattach() == {SESSION: "resumed"}
    assert f"{unit.UNIT_PREFIX}{SESSION}" in fake_system.stopped
    wait_for(lambda: SESSION in again._codex and again._codex[SESSION].protocol is not None)
    register(context, (FOLLOW_UP, "Go on."))
    assert again.submit_codex(SESSION, FOLLOW_UP, "Go on.") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert (len(launcher.processes), resumed(launcher)) == (2, [("thread/resume", THREAD)])
    assert turns(launcher) == ["Go on."]  # nothing of the earlier turn runs again
    wait_for(lambda: state_of(context) == "idle")
    assert state_records(context)[: len(before)] == before
    assert "failed" not in state_records(context)
    assert context.state.session(SESSION).token_sha256 != token  # type: ignore[union-attr]
    assert again.reattach() == {}


def test_a_turn_that_ends_while_the_restart_stops_its_unit_leaves_no_session_without_a_worker(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    set_state(context, "working")
    real_stop_unit = again.system.stop_unit

    def turn_ends(name: str) -> None:
        monkeypatch.setattr(again.system, "stop_unit", real_stop_unit)
        set_state(context, "idle")
        real_stop_unit(name)

    monkeypatch.setattr(again.system, "stop_unit", turn_ends)
    assert again.reattach() == {SESSION: "failed"}
    assert (state_of(context), failures(context)) == ("failed", ["agent_exited"])
    assert (again._reloading, again._codex) == ({}, {})
    assert len(launcher.processes) == 1


def test_a_window_that_waits_for_its_first_prompt_still_waits_after_a_restart(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request(initial_prompt=None))
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "prompt_delivering")
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: context.state.session(SESSION).claude_session_id == RENEWED)  # type: ignore[union-attr]
    assert resumed(launcher) == [("thread/start", None)]  # a conversation without a turn cannot be resumed
    assert (state_of(context), again.waits_fresh(SESSION)) == ("prompt_delivering", True)
    assert "failed" not in state_records(context)


def test_a_start_goes_on_after_a_restart_and_its_prompt_runs_once(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)
    launcher.listed = None  # the program has not listed its tools yet: the prompt still waits
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: bool(launcher.processes) and bool(resumed(launcher)))
    assert state_of(context) == "agent_starting"
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "idle")
    assert turns(launcher) == ["Summarise the repository."]
    assert "failed" not in state_records(context)


def hold_after(manager: sessions.SessionManager, monkeypatch: pytest.MonkeyPatch, taken: int) -> threading.Event:
    """The worker takes its prompt number ``taken`` from the queue and does nothing with it until it is told to stop."""
    held, count = threading.Event(), iter(range(1, taken + 2))

    def listed(_session_id: str, running: Any, _process: Any) -> bool:
        if next(count) < taken:
            return True
        held.set()
        running.stop.wait(5)
        return False

    monkeypatch.setattr(manager, "_orchestrator_listed", listed)
    return held


@pytest.mark.parametrize("behind", [False, True])
def test_a_restart_between_taking_and_accepting_the_first_prompt_loses_nothing(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, behind: bool
) -> None:
    """The worker holds the initial prompt, alone or ``behind`` one that came during the start and ran before it (the
    session is no longer starting then): the next worker runs it, once."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    held = hold_after(manager, monkeypatch, 2 if behind else 1)
    listed, gate = manager._piped_tools, threading.Event()
    monkeypatch.setattr(manager, "_piped_tools", lambda *args: gate.wait(5) and listed(*args))
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    if behind:
        register(context, (FOLLOW_UP, "Early."))
        assert manager.submit_codex(SESSION, FOLLOW_UP, "Early.") is True
    gate.set()
    assert held.wait(5)
    assert state_of(context) == ("idle" if behind else "agent_starting")
    prompt_file = Path(manager._deferred_file(SESSION))
    assert prompt_file.is_file()
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: len(records(context, "session.output")) == (2 if behind else 1))
    wait_for(lambda: state_of(context) == "idle")
    assert turns(launcher) == ["Summarise the repository."]
    assert state_records(context).count("prompt_accepted") == (2 if behind else 1)
    assert "failed" not in state_records(context)
    assert not prompt_file.exists()


def test_a_launch_records_the_first_prompt_the_worker_before_had_taken(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reload starts the next worker while the initial prompt is with neither: a restart still finds it."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    held = hold_after(manager, monkeypatch, 1)
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    assert held.wait(5)
    recorded = manager._meta(SESSION)["run"]
    assert SESSION not in manager._deferred
    manager._remember_piped(SESSION, manager._codex[SESSION].start, recorded["since"])
    kept = manager._deferred_file_read(SESSION)
    assert kept is not None
    assert manager._meta(SESSION)["run"]["deferred_prompt_id"] == recorded["deferred_prompt_id"] == kept[0]


def test_a_worker_told_to_stop_leaves_the_first_prompt_to_the_next_one(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop comes after the program listed its tools and before the worker takes the initial prompt."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    reached = threading.Event()

    def listed(_session_id: str, running: Any) -> bool:
        reached.set()
        return bool(running.stop.wait(5))

    monkeypatch.setattr(manager, "_piped_tools", listed)
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    running = manager._codex[SESSION]
    assert reached.wait(5)
    running.stop.set()
    assert running.thread is not None
    running.thread.join(5)
    assert not running.thread.is_alive()
    assert SESSION in manager._deferred
    assert running.prompts.empty()
    assert state_of(context) == "agent_starting"


def test_a_refused_first_prompt_is_not_kept_for_a_restart(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)

    def withdrawn(session_id: str, _running: Any, _process: Any) -> bool:
        kept = manager._deferred_file_read(session_id)
        assert kept is not None
        with context.journal.transaction() as db:
            assert withdraw(db, session_id, kept[0])
        return True

    monkeypatch.setattr(manager, "_orchestrator_listed", withdrawn)
    manager.create(codex_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: not Path(manager._deferred_file(SESSION)).exists())
    assert turns(launcher) == []
    assert "prompt_accepted" not in state_records(context)


@pytest.mark.parametrize("typed", [False, True])
def test_a_prompt_that_runs_again_after_a_restart_keeps_its_sender_line(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, typed: bool
) -> None:
    """The restart comes right after the acceptance, before the worker wrote the turn file a second time. A ``typed``
    text that is the one of a waiting registration is accepted as that one, with its sender."""
    launcher = started(manager, context)
    running, held = manager._codex[SESSION], threading.Event()

    def accepted(*_args: Any, **_options: Any) -> None:
        held.set()
        running.stop.wait(5)

    monkeypatch.setattr(manager, "_codex_run", accepted)
    line = "agent.example instruction from: a person"
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, " Build it.\n", line)
    if typed:
        assert manager._queue_typed(running, Typed("prompt", " Build it.\n", lambda _answer: None))
    else:
        assert manager.submit_codex(SESSION, FOLLOW_UP, " Build it.\n") is True
    assert held.wait(5)
    assert state_of(context) == "working"
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "idle")
    assert turns(launcher) == [f"Build it.\n\n{line}"]


def hold_the_turn(
    launcher: ThreadLauncher, monkeypatch: pytest.MonkeyPatch, *, answered: bool, recorded: bool
) -> threading.Event:
    """The newest process of the program takes the next turn and does no more on it than ``answered`` (its answer to the
    turn) and ``recorded`` (the prompt in its conversation) say."""
    process = launcher.processes[-1].transport
    write = process.write
    held = threading.Event()

    def silent(data: bytes) -> None:
        value = json.loads(data)
        if value.get("method") != "turn/start":
            write(data)
            return
        process.requests.append(value)
        if recorded:
            had_a_turn(launcher.home, process.thread, value["params"]["input"][0]["text"])
        if answered:
            process._send({"id": value["id"], "result": {"turn": {"id": "turn-held"}}})
        held.set()

    monkeypatch.setattr(process, "write", silent)
    return held


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("answered", [True, False])
def test_a_running_turn_goes_on_after_a_restart_and_its_prompt_is_neither_lost_nor_repeated(
    manager: sessions.SessionManager,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
    answered: bool,
    recorded: bool,
) -> None:
    """The restart comes between the prompt and the program's answer, or between that answer and its record: only the
    record decides whether the prompt runs again. The same words in an earlier turn are no record of this one."""
    launcher = started(manager, context)
    had_a_turn(launcher.home, THREAD, "Build it.")
    held = hold_the_turn(launcher, monkeypatch, answered=answered, recorded=recorded)
    register(context, (FOLLOW_UP, "Build it."))
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Build it.") is True
    assert held.wait(5)
    turn_file = Path(manager._turn_file(SESSION))
    assert turn_file.stat().st_mode & 0o777 == 0o600
    again = restarted(manager, launcher)
    assert state_of(context) == "working"
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "idle")
    assert resumed(launcher) == [("thread/resume", THREAD)]
    (text,) = turns(launcher)
    if recorded:
        assert "Build it." not in text
        assert sessions.RESTARTED_SENTENCE in text
    else:
        assert text == "Build it."
    wait_for(lambda: not turn_file.exists())  # right after the state that says no turn runs
    found = records(context, "session.state")
    assert [record["state"] for record in found].count("prompt_accepted") == 2  # the first prompt and this one
    assert "failed" not in [record["state"] for record in found]


def test_a_first_turn_that_was_answered_but_not_recorded_runs_again_on_a_new_conversation(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The program's answer is no evidence of a turn: the thread has no rollout, so the program would refuse to resume
    it and the session would fail before its text ran again."""
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request(initial_prompt=None))
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "prompt_delivering")
    hold_the_turn(launcher, monkeypatch, answered=True, recorded=False)
    answered = threading.Event()
    assert manager._queue_typed(manager._codex[SESSION], Typed("prompt", "Build it.", lambda _answer: answered.set()))
    assert answered.wait(5)
    assert manager._meta(SESSION)[sessions.UNUSED_THREAD] == THREAD
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "idle")
    assert (resumed(launcher), turns(launcher)) == ([("thread/start", None)], ["Build it."])
    assert again._meta(SESSION)[sessions.UNUSED_THREAD] is None  # the turn is over: its thread is resumed from now on
    assert "failed" not in state_records(context)


def test_a_turn_without_an_end_or_a_record_leaves_its_thread_unused(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context)
    manager._codex_unused(SESSION, THREAD)
    rollout = rollout_file(launcher.home, THREAD)
    kept = rollout.read_bytes()
    rollout.unlink()
    manager._codex_used(SESSION, completed=False)
    assert manager._meta(SESSION)[sessions.UNUSED_THREAD] == THREAD
    rollout.write_bytes(kept)
    manager._codex_used(SESSION, completed=False)
    assert manager._meta(SESSION)[sessions.UNUSED_THREAD] is None


def test_a_restart_at_the_end_of_a_turn_finds_neither_its_output_nor_its_end(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process ends after the program finished the turn and before the guest journaled that: the turn is continued,
    and no output of it is journaled that would make the continuation a second one."""
    launcher = started(manager, context)
    running, held, ended = manager._codex[SESSION], threading.Event(), turn_rules.piped_turn_ended

    def dies(*_args: Any) -> Any:
        held.set()
        running.stop.wait(5)
        raise OSError("the process ended")

    monkeypatch.setattr(turn_rules, "piped_turn_ended", dies)
    register(context, (FOLLOW_UP, "Build it."))
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Build it.") is True
    assert held.wait(5)
    assert (state_of(context), len(records(context, "session.output"))) == ("working", 1)
    monkeypatch.setattr(turn_rules, "piped_turn_ended", ended)
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "idle")
    (text,) = turns(launcher)
    assert sessions.RESTARTED_SENTENCE in text
    assert len(records(context, "session.output")) == 2


def test_the_output_of_a_turn_and_its_end_are_journaled_together(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(manager, context)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(replace(session, state="working"))
    record = Record("session.output", {"message_id": "m", "role": "assistant", "text": "t", "turn": 2}, "m")
    insert = context.journal.insert

    def full(db: Any, kind: str, *args: Any) -> int:
        if kind == "session.state":
            raise OSError(errno.ENOSPC, "full")
        return insert(db, kind, *args)

    monkeypatch.setattr(context.journal, "insert", full)
    with pytest.raises(OSError, match="full"):
        manager._codex_idle(SESSION, record=record)
    assert (state_of(context), len(records(context, "session.output"))) == ("working", 1)
    monkeypatch.setattr(context.journal, "insert", insert)
    manager._codex_idle(SESSION, record=record)
    assert (state_of(context), len(records(context, "session.output"))) == ("idle", 2)


def test_what_cannot_be_told_from_the_conversation_runs_again(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """An accepted prompt the program did not get yet, an unknown length, a conversation that cannot be read."""
    launcher = started(manager, context)
    session = context.state.session(SESSION)
    assert session is not None
    before = contexts.rollout_length(session)
    had_a_turn(launcher.home, THREAD, "Zähle\n„alles“.")
    manager._turn_file_write(SESSION, "Zähle\n„alles“.", before)
    assert manager._unrecorded_turn(session) is None
    manager._turn_file_write(SESSION, "Zähle\n„alles“.", contexts.rollout_length(session))
    assert manager._unrecorded_turn(session) == "Zähle\n„alles“."
    manager._turn_file_write(SESSION, "Zähle\n„alles“.", None)
    assert manager._unrecorded_turn(session) == "Zähle\n„alles“."
    manager._turn_file_write(SESSION, "Zähle\n„alles“.", before)
    rollout_file(launcher.home, THREAD).unlink()
    assert manager._unrecorded_turn(session) == "Zähle\n„alles“."
    assert contexts.rollout_length(session) == 0
    assert contexts.rollout_length(replace(session, claude_session_id=None)) == 0
    assert contexts.rollout_length(replace(session, workspace="/nowhere/work")) is None
    assert not contexts.rollout_holds(replace(session, workspace="/nowhere/work"), "x", 0)


def opened_again(launcher: ThreadLauncher, units: int) -> bool:
    return len(launcher.processes) == units and resumed(launcher) == [("thread/resume", THREAD)]


def runtime(launcher: ThreadLauncher) -> str:
    """The limit systemd applies to the newest unit: the last one of the property list."""
    return [arg for arg in launcher.commands[-1] if arg.startswith("RuntimeMaxSec=")][-1]


def test_a_restart_never_extends_the_runtime_of_a_session(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    """The unit of the first program goes on with its limit (`test_restart`); the second one's next unit gets the rest,
    counted from the first unit also after several restarts, and ends by the limit like every other one."""
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    launcher = started(manager, context, limits={**LIMITS, "rest_at_limit": True})
    allowed = LIMITS["runtime_max_sec"]
    assert runtime(launcher) == f"RuntimeMaxSec={allowed}"
    for units, passed in ((2, 600.5), (3, 700)):
        clock[0] = 100 + passed
        manager = restarted(manager, launcher)
        assert manager.reattach() == {SESSION: "resumed"}
        wait_for(partial(opened_again, launcher, units))
        assert runtime(launcher) == f"RuntimeMaxSec={int(allowed - passed)}"
    clock[0] = 100 + allowed + 60  # the control process was away when the limit came
    manager = restarted(manager, launcher)
    fake_system.ends[f"{unit.UNIT_PREFIX}{SESSION}"] = {"runtime_limit": True}
    assert manager.reattach() == {SESSION: "resumed"}
    wait_for(partial(opened_again, launcher, 4))
    assert runtime(launcher) == "RuntimeMaxSec=1"
    launcher.processes[-1].transport.close()  # systemd ends the unit
    wait_for(lambda: state_of(context) == "suspended")
    assert "failed" not in state_records(context)


def test_a_turn_at_the_limit_fails_after_a_restart_as_the_first_programs(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    launcher = started(manager, context, limits={**LIMITS, "rest_at_limit": True})
    held = hold_the_turn(launcher, monkeypatch, answered=True, recorded=True)
    register(context, (FOLLOW_UP, "Build it."))
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Build it.") is True
    assert held.wait(5)
    clock[0] += LIMITS["runtime_max_sec"]
    again = restarted(manager, launcher)
    fake_system.ends[f"{unit.UNIT_PREFIX}{SESSION}"] = {"runtime_limit": True}
    monkeypatch.setattr(ThreadTransport, "write", lambda transport, _data: transport.close())  # it ends at once
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: state_of(context) == "failed")
    last = records(context, "session.state")[-1]
    assert last["reason"] == "agent_exited"  # not `agent_start_failed`: the run is as old as its first unit
    assert last["details"]["runtime_limit"] is True
    assert last["details"]["run_seconds"] >= LIMITS["runtime_max_sec"]


def test_a_session_without_a_lifetime_has_none_after_a_restart(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context, limits={**LIMITS, "runtime_unbounded": True})
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: len(launcher.commands) == 2)
    assert runtime(launcher) == "RuntimeMaxSec=infinity"


def test_a_prompt_that_comes_before_the_start_up_hook_waits_for_the_next_worker(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    register(context, (FOLLOW_UP, "Early."))
    assert again.submit_codex(SESSION, FOLLOW_UP, "Early.") is True
    assert again.submit_codex(SESSION, FOLLOW_UP, "Early.") is True  # kept once
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(lambda: turns(launcher) == ["Early."])
    wait_for(lambda: state_of(context) == "idle")


def test_a_session_stopped_before_the_start_up_hook_stays_stopped(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    register(context, (FOLLOW_UP, "Early."))
    assert again.submit_codex(SESSION, FOLLOW_UP, "Early.") is True
    again.stop(SESSION)
    assert again.reattach() == {}
    assert (state_of(context), len(launcher.processes), again._reloading) == ("stopped", 1, {})


def test_the_start_up_hook_leaves_a_reload_of_this_process_alone(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, fake_system: Any
) -> None:
    """The control process serves requests before its start-up hook: the hook must not take the worker a reload is
    replacing for one of the former process."""
    launcher = started(manager, context)
    stop_unit, before = manager.system.stop_unit, len(fake_system.stopped)
    found: list[dict[str, str]] = []

    def meanwhile(name: str) -> None:
        monkeypatch.setattr(manager.system, "stop_unit", stop_unit)
        found.append(manager.reattach())
        stop_unit(name)

    monkeypatch.setattr(manager.system, "stop_unit", meanwhile)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    assert (found, manager._reloading) == ([{}], {})
    wait_for(partial(opened_again, launcher, 2))
    assert len(fake_system.stopped) == before + 1
    assert state_of(context) == "idle"


@pytest.mark.parametrize("during", ["the stop", "the reads"])
def test_the_start_up_hook_touches_nothing_of_a_worker_that_came_meanwhile(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    """While the hook stops the former unit, or reads what it left, the session is suspended and started again: that
    worker stays, with its pane and its turn."""
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    stop_unit, resumes = again.system.stop_unit, again._codex_resumes
    kept = Path(again.paths.launch_dir, f"{SESSION}.kept")

    def wake() -> None:
        again.stop(SESSION, "suspended")
        again.create(codex_request(resume_claude_session_id=THREAD, initial_prompt=None))
        assert again.start(SESSION) is True
        kept.touch()
        again._turn_file_write(SESSION, "Its turn.", None)

    def stopping(name: str) -> None:
        monkeypatch.setattr(again.system, "stop_unit", stop_unit)
        stop_unit(name)
        wake()

    def reading(session: Session) -> bool:
        monkeypatch.setattr(again, "_codex_resumes", resumes)
        wake()
        return resumes(session)

    if during == "the stop":
        monkeypatch.setattr(again.system, "stop_unit", stopping)
    else:
        monkeypatch.setattr(again, "_codex_resumes", reading)
    assert again.reattach() == {}
    wait_for(partial(opened_again, launcher, 2))
    assert kept.exists()
    assert Path(again._turn_file(SESSION)).exists()
    assert again._reloading == {}
    assert again._codex[SESSION].stop.is_set() is False
    wait_for(lambda: state_of(context) == "idle")


def test_the_start_up_hook_clears_what_the_former_process_left_under_the_lock(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No request starts the session anew between the hook's last look and the end of its clean-up."""
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    close_pane, free = again._close_pane, list[bool]()

    def try_lock() -> None:
        free.append(again._lock.acquire(blocking=False))
        if free[-1]:
            again._lock.release()

    def probed(session_id: str) -> None:
        probe = threading.Thread(target=try_lock)
        probe.start()
        probe.join(5)
        close_pane(session_id)

    monkeypatch.setattr(again, "_close_pane", probed)
    assert again.reattach() == {SESSION: "resumed"}
    assert free == [False]
    wait_for(partial(opened_again, launcher, 2))


def test_a_resumed_session_takes_no_prompt_for_the_worker_of_the_former_process(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start-up hook meets a suspend that runs and leaves the session to it. After the resume a prompt that comes
    before the start is refused, as before every start: the stand-in it waited with would never run it."""
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    register(context, (FOLLOW_UP, "Early."), (QUEUED, "Between."))
    assert again.submit_codex(SESSION, FOLLOW_UP, "Early.") is True
    stop_unit, found = again.system.stop_unit, list[dict[str, str]]()

    def meanwhile(name: str) -> None:
        monkeypatch.setattr(again.system, "stop_unit", stop_unit)
        found.append(again.reattach())
        stop_unit(name)

    monkeypatch.setattr(again.system, "stop_unit", meanwhile)
    again.stop(SESSION, "suspended")
    assert found == [{}]
    again.create(codex_request(resume_claude_session_id=THREAD, initial_prompt=None))
    with pytest.raises(sessions.SessionError) as raised:
        again.submit_codex(SESSION, QUEUED, "Between.")
    assert (raised.value.code, again._reloading) == ("state_conflict", {})
    assert again.start(SESSION) is True
    wait_for(partial(opened_again, launcher, 2))
    wait_for(lambda: state_of(context) == "idle")


def test_a_session_resumed_during_its_reload_takes_no_prompt_for_the_worker_before(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = started(manager, context)
    register(context, (QUEUED, "Between."))
    stop_unit = manager.system.stop_unit

    def meanwhile(name: str) -> None:
        monkeypatch.setattr(manager.system, "stop_unit", stop_unit)
        stop_unit(name)
        manager.stop(SESSION, "suspended")
        manager.create(codex_request(resume_claude_session_id=THREAD, initial_prompt=None))
        with pytest.raises(sessions.SessionError) as raised:
            manager.submit_codex(SESSION, QUEUED, "Between.")
        assert raised.value.code == "state_conflict"

    monkeypatch.setattr(manager.system, "stop_unit", meanwhile)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is False
    assert (state_of(context), manager._reloading) == ("sandbox_ready", {})
    assert manager.start(SESSION) is True
    wait_for(partial(opened_again, launcher, 2))
    wait_for(lambda: state_of(context) == "idle")


# -- threads that cannot start, for both programs ---------------------------------------------------------------------


WORKER, WATCHER = "agent-guest-codex", "agent-guest-session"
"""The names of a piped session's worker and of the one thread that watches the sessions of both programs."""


def refuse_thread(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The system has no room for a thread of that name (``RuntimeError``, as Python raises it)."""
    start = threading.Thread.start

    def refused(thread: threading.Thread) -> None:
        if thread.name == name:
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refused)


def ended_without_an_agent(manager: sessions.SessionManager, context: ControlContext) -> None:
    """The session failed as one whose agent is gone, and nothing counts as its agent any more."""
    assert (state_of(context), failures(context)) == ("failed", ["agent_exited"])
    assert (manager._running, manager._codex, manager._reloading) == ({}, {}, {})
    assert manager._rerunning == set()


@pytest.mark.parametrize(("program", "thread"), [("claude", WATCHER), ("codex", WATCHER), ("codex", WORKER)])
def test_a_start_without_its_thread_ends_the_session(
    manager: sessions.SessionManager,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
    fake_system: Any,
    *,
    program: str,
    thread: str,
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)
    manager.create(codex_request() if program == "codex" else request())
    with monkeypatch.context() as patched:
        refuse_thread(patched, thread)
        with pytest.raises(RuntimeError, match="new thread"):
            manager.start(SESSION)
    ended_without_an_agent(manager, context)
    assert f"{unit.UNIT_PREFIX}{SESSION}" in fake_system.stopped
    assert launcher.processes == []
    manager.create(request(session_id=OTHER, initial_prompt=None))
    assert manager.start(OTHER) is True  # the next session is watched again
    assert set(manager._running) == {OTHER}


@pytest.mark.parametrize("program", ["claude", "codex"])
def test_a_reload_without_its_thread_ends_the_session(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    def refused(*_args: Any) -> None:
        raise RuntimeError("can't start new thread")

    if program == "codex":
        started(manager, context)
        refuse_thread(monkeypatch, WORKER)
    else:
        manager.create(request())
        assert manager.start(SESSION) is True
        session = context.state.session(SESSION)
        assert session is not None
        context.state.save_session(replace(session, state="idle", claude_session_id=THREAD))
        monkeypatch.setattr(manager, "_watch_in", refused)  # the watchers' thread runs already
    with pytest.raises(RuntimeError, match="new thread"):
        manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE)
    ended_without_an_agent(manager, context)


@pytest.mark.parametrize("program", ["claude", "codex"])
def test_a_session_without_its_thread_after_a_restart_ends(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    launcher = ThreadLauncher()
    if program == "codex":
        launcher = started(manager, context)
    else:
        manager.create(request())
        assert manager.start(SESSION) is True
    again = restarted(manager, launcher)
    refuse_thread(monkeypatch, WORKER if program == "codex" else WATCHER)
    assert again.reattach() == {SESSION: "failed"}
    ended_without_an_agent(again, context)


def test_a_reload_that_cannot_be_prepared_leaves_the_worker_as_it_was(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`test_reload.test_a_replacement_that_cannot_be_prepared_leaves_the_agent_as_it_was` for the second program."""
    launcher = started(manager, context)
    running = manager._codex[SESSION]

    def broken() -> str:
        raise OSError("no random")

    with monkeypatch.context() as patched:
        patched.setattr(sessions, "new_token", broken)
        with pytest.raises(OSError, match="no random"):
            manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE)
    assert manager._codex[SESSION] is running
    assert (running.stop.is_set(), manager._reloading, state_of(context)) == (False, {}, "idle")
    register(context, (FOLLOW_UP, "Go on."))
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Go on.") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)  # the same worker still runs prompts
    assert len(launcher.processes) == 1
    manager.stop(SESSION)


def test_a_pane_that_cannot_be_removed_does_not_end_the_session(
    manager: sessions.SessionManager,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launcher = started(manager, context)
    again = restarted(manager, launcher)
    kill_session = again.tmux.kill_session

    def hangs(name: str) -> bool:
        if len(launcher.processes) > 1:
            return kill_session(name)
        raise subprocess.TimeoutExpired(["tmux"], 10)

    monkeypatch.setattr(again.tmux, "kill_session", hangs)
    Path(again.paths.launch_dir, f"{SESSION}.left").mkdir()  # no file: it cannot be unlinked
    assert again.reattach() == {SESSION: "resumed"}
    wait_for(partial(opened_again, launcher, 2))
    assert (state_of(context), again._reloading) == ("idle", {})
    assert capsys.readouterr().err.count(f"clean-up of session {SESSION} not finished") == 2


def test_an_error_of_one_session_ends_that_one_and_keeps_no_other_from_going_on(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = started(manager, context)
    manager.create(request(session_id=OTHER, initial_prompt=None))
    assert manager.start(OTHER) is True
    again = restarted(manager, launcher)
    register(context, (FOLLOW_UP, "Early."))
    assert again.submit_codex(SESSION, FOLLOW_UP, "Early.") is True

    def broken(_name: str) -> None:
        raise OSError("no process")

    monkeypatch.setattr(again.system, "stop_unit", broken)
    assert again.reattach() == {SESSION: "failed", OTHER: "watched"}
    [failed] = [body for body in records(context, "session.state") if body["state"] == "failed"]
    assert failed["reason"] == "agent_exited"
    assert (state_of(context), again._reloading, len(launcher.processes)) == ("failed", {}, 1)
    with pytest.raises(sessions.SessionError):  # no prompt waits for a worker that never comes
        again.submit_codex(SESSION, FOLLOW_UP, "Early.")


def test_after_a_boot_of_the_vm_the_session_ends_as_the_first_programs(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = started(manager, context)
    Path(manager.paths.harness_file(SESSION)).unlink()  # below /run: a boot leaves none
    again = restarted(manager, launcher)
    assert again.reattach() == {SESSION: "failed"}
    assert records(context, "session.state")[-1]["reason"] == "agent_exited"
    assert len(launcher.processes) == 1


def test_the_recorded_start_holds_no_token_and_no_prompt(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    started(manager, context)
    kept = manager._meta(SESSION)["run"]["start"]
    assert set(kept) == set(sessions.KEPT_START)
    assert "Summarise the repository." not in json.dumps(manager._meta(SESSION))


def test_a_full_disk_keeps_no_older_turn(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(manager, context)
    session = context.state.session(SESSION)
    assert session is not None
    manager._turn_file_write(SESSION, "older", None)
    assert manager._unrecorded_turn(session) == "older"

    def full(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr("tempfile.mkstemp", full)
    manager._turn_file_write(SESSION, "newer", None)
    assert manager._unrecorded_turn(session) is None


def test_a_failed_write_leaves_no_temporary_file(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(manager, context)
    manager._deferred_file_write(SESSION, (FOLLOW_UP, "older"))

    def full(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr("os.replace", full)
    manager._turn_file_write(SESSION, "newer", None)
    with pytest.raises(OSError, match="full"):
        manager._deferred_file_write(SESSION, (FOLLOW_UP, "newer"))
    kept = manager._meta(SESSION)
    with pytest.raises(OSError, match="full"):
        manager._write_meta(SESSION, {**kept, "stopped_at": 1})
    base = Path(manager.paths.session_dir(SESSION))
    assert [*base.glob(".turn-*"), *base.glob(".prompt-*"), *Path(manager.paths.meta_dir).glob(".meta-*")] == []
    assert manager._deferred_file_read(SESSION) == (FOLLOW_UP, "older")
    assert kept
    assert manager._meta(SESSION) == kept
