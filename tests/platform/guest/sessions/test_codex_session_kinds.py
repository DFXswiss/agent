"""Every session kind of the first program for the second one (ADR-1027, the owner's decision of 2026-12-14): a subagent
with a rights profile, the thread recorded as the session's conversation, a resume and a restore on that thread with
the session notice, and the claimed main orchestrator's reload with its second MCP server (``agent_guest.sessions``).

The fake program answers ``thread/start`` with a new thread and ``thread/resume`` with the thread it was asked for;
nothing real runs (``test_codex_lifecycle.py`` holds the rest of the program's life)."""

from __future__ import annotations

import json
import queue
import threading
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import harness, orchestrator, relay, sessions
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
HANDED = "01a1ee56-5e00-7001-8f1b-340691d99f02"
QUEUED = "01a1ee56-5e00-7001-8f1b-340691d99f03"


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
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = ThreadLauncher()
    enable(manager, launcher)  # type: ignore[arg-type]
    manager.create(codex_request(resume_claude_session_id=THREAD))
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    [resume] = [value for value in launcher.requests() if value.get("method") == "thread/resume"]
    assert resume["params"]["threadId"] == THREAD
    assert "path" not in resume["params"]  # the pinned version refuses it without an experimental API (Review 2)
    [initialize] = [value for value in launcher.requests() if value.get("method") == "initialize"]
    assert initialize["params"] == {"clientInfo": {"name": "agent-guest", "version": "1"}}  # no capabilities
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
    enable(manager, launcher)  # type: ignore[arg-type]
    facts = [f"- fact {i:03d} " + "f" * 90 for i in range(200)]
    manager.create(codex_request(resume_claude_session_id=THREAD, harness={"context_markdown": "\n".join(facts)}))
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
    enable(manager, launcher)  # type: ignore[arg-type]
    take, handed = sessions._take_facts, list[str | None]()

    def bounded(meta: dict[str, Any]) -> str | None:
        handed.append(take(meta) if len(handed) < 10 else None)
        return handed[-1]

    monkeypatch.setattr(sessions, "_take_facts", bounded)
    facts = ["- fact", "- " + "f" * 9000, "- fact"]
    manager.create(codex_request(resume_claude_session_id=THREAD, harness={"context_markdown": "\n".join(facts)}))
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
    enable(manager, ThreadLauncher(answer="019b1e2a-7c00-7000-8000-0000000000ff"))  # type: ignore[arg-type]
    manager.create(codex_request(resume_claude_session_id=THREAD))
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
    enable(manager, ThreadLauncher())  # type: ignore[arg-type]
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
    enable(manager, launcher)  # type: ignore[arg-type]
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
    enable(manager, launcher)  # type: ignore[arg-type]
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


class SteppedQueue(queue.Queue[tuple[str, str] | None]):
    """A queue whose first release of its mutex once ``armed`` lets the old worker's ``get`` take what is at the head
    then (``taken``): the moment between two steps of a drain that would take the prompts one at a time."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.taken: list[tuple[str, str] | None] = []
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
    enable(manager, launcher)  # type: ignore[arg-type]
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
        for taken in [prompt for prompt in steps.taken if prompt is not None]:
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
    enable(manager, ThreadLauncher())  # type: ignore[arg-type]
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

    def watched(registry: PromptRegistry, session_id: str, text: str, prompt_id: str | None = None) -> Any:
        def try_lock() -> None:
            free = manager._lock.acquire(blocking=False)
            if free:
                manager._lock.release()
            held.append(not free)

        probe = threading.Thread(target=try_lock)
        probe.start()
        probe.join()
        return decide(registry, session_id, text, prompt_id=prompt_id)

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
    enable(manager, launcher)  # type: ignore[arg-type]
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
