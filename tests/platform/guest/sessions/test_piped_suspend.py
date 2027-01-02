"""A session of the second program pauses, rests and goes on after a failed turn like one of the first
(``sessions.SessionManager.suspend_piped``, ``_codex_run``): the suspend by the control route from every state, with a
prompt that waits, and the resume after it; the error class of a failed turn and the turn after it.

Real workers over the fake program of ``test_codex_session_kinds.py``, whose turns can also be held until an interrupt,
fail or break the protocol; no executable, no provider."""

from __future__ import annotations

import json
import queue
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import delivery, orchestrator, prompts, sessions
from agent_guest.codex_terminal import Typed
from agent_guest.control import ControlContext
from agent_guest.control_routes import control as control_routes
from agent_guest.prompts import PromptRegistry
from agent_guest.sandbox import unit
from agent_guest.state import StateError
from tests.platform.guest.sessions import test_agy_lifecycle as third
from tests.platform.guest.sessions.conftest import LIMITS, SESSION, FakeSystem
from tests.platform.guest.sessions.test_codex_lifecycle import FOLLOW_UP, codex_request, records, state_of, wait_for
from tests.platform.guest.sessions.test_codex_session_kinds import (
    HANDED,
    QUEUED,
    SENTENCE,
    THREAD,
    ThreadLauncher,
    ThreadProcess,
    ThreadTransport,
    enable,
    had_a_turn,
    relay_upstream,  # noqa: F401 - the same stand-ins for every test of this module
    rollouts_of_this_user,  # noqa: F401
    turns,
)

PRIVATE = "private provider text"
ORDERED = {**LIMITS, "rest_at_limit": True}
"""The limits of a main session's start with the hub's order `rest_at_limit`."""


class Steered(ThreadTransport):
    """The fake program whose turns follow ``behave``: ``hold`` runs until it is interrupted, ``broken`` breaks the
    protocol, an error information fails the turn, None completes it."""

    behave: Any = None

    def write(self, data: bytes) -> None:
        value = json.loads(data)
        method = value.get("method")
        if method == "turn/interrupt":
            self.requests.append(value)
            self._send({"id": value["id"], "result": {}})
            self._ended({"id": value["params"]["turnId"], "status": "interrupted"})
            return
        if method != "turn/start" or self.behave is None:
            super().write(data)
            return
        self.requests.append(value)
        had_a_turn(self.home, self.thread, value["params"]["input"][0]["text"])
        self.turn += 1
        turn = f"turn-{self.turn}"
        self._send({"id": value["id"], "result": {"turn": {"id": turn}}})
        if self.behave == "broken":
            self._send({"method": "response.failed", "params": {"threadId": self.thread, "turnId": turn}})
        elif self.behave != "hold":
            self._ended({"id": turn, "status": "failed", "error": {"message": PRIVATE, **self.behave}})

    def _ended(self, turn: dict[str, Any]) -> None:
        self._send({"method": "turn/completed", "params": {"threadId": self.thread, "turn": turn}})


@dataclass
class SteeredLauncher(ThreadLauncher):
    transports: list[Steered] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> ThreadProcess:
        transport = Steered(self.home, self.listed, self.answer)
        self.transports.append(transport)
        process = ThreadProcess(transport)
        self.processes.append(process)
        return process


def launched(
    manager: sessions.SessionManager, context: ControlContext, *, prompt: bool = True, **changes: Any
) -> SteeredLauncher:
    launcher = SteeredLauncher()
    enable(manager, launcher)
    body = codex_request(**changes)
    if not prompt:
        body.pop("initial_prompt")
    manager.create(body)
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == ("idle" if prompt else "prompt_delivering"))
    return launcher


def resumed(manager: sessions.SessionManager, context: ControlContext, **changes: Any) -> None:
    """The runner's resume of a suspended session; its prompts follow as registrations."""
    body = codex_request(resume_claude_session_id=THREAD, **changes)
    body.pop("initial_prompt")
    manager.create(body)
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "prompt_delivering")


def prompted(manager: sessions.SessionManager, context: ControlContext, prompt_id: str, text: str) -> None:
    PromptRegistry(context.journal, context.state).register(SESSION, prompt_id, text, None)
    assert manager.submit_codex(SESSION, prompt_id, text) is True


def working(manager: sessions.SessionManager, context: ControlContext, launcher: SteeredLauncher) -> None:
    """A turn that runs until it is interrupted."""
    launcher.transports[-1].behave = "hold"
    prompted(manager, context, FOLLOW_UP, "Work.")
    protocol = manager._codex[SESSION].protocol

    def runs() -> bool:
        active = getattr(protocol, "_active", None)
        return state_of(context) == "working" and active is not None and active.turn_id is not None

    wait_for(runs)
    launcher.transports[-1].behave = None


def states(context: ControlContext) -> list[str]:
    return [str(body["state"]) for body in records(context, "session.state")]


def ends(context: ControlContext) -> list[dict[str, Any]]:
    """The turn ends the runner reads (`agent_runner.subagents.results.turn_end`)."""
    return [body for body in records(context, "session.hook") if body["event"] in ("Stop", "StopFailure")]


def all_turns(launcher: SteeredLauncher) -> list[str]:
    return [text for index in range(len(launcher.processes)) for text in turns(launcher, index)]


def test_an_idle_session_is_suspended_and_its_next_prompt_continues_the_thread(
    manager: sessions.SessionManager, context: ControlContext, fake_system: Any
) -> None:
    launcher = launched(manager, context)
    control_routes.suspend(context, SESSION)
    assert state_of(context) == "suspended"
    assert unit.UNIT_PREFIX + SESSION in fake_system.stopped
    assert SESSION not in manager._codex
    control_routes.suspend(context, SESSION)  # again: answered without an error
    assert "failed" not in states(context)
    paused = len(states(context))
    resumed(manager, context)
    # ready is no end of a turn: the runner would take `idle` for one (`agent_runner.model.retry`, Review 2 of #5156)
    assert "idle" not in states(context)[paused:]
    # only the facts of a conversation that is too long still take it for one (ADR-064 section 1b)
    marked = [body for body in records(context, "session.state") if "turn_settled" in body]
    assert [(body["state"], body["turn_settled"]) for body in marked] == [("prompt_delivering", True)]
    assert (manager.waits_resumed(SESSION), manager.waits_fresh(SESSION)) == (True, False)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True  # it is between its turns
    assert (state_of(context), manager.waits_resumed(SESSION)) == ("prompt_delivering", True)
    prompted(manager, context, FOLLOW_UP, "Go on.")
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert states(context)[paused:].count("prompt_accepted") == 1
    methods = [value.get("method") for value in launcher.requests()]
    assert "thread/resume" in methods
    assert "thread/start" not in methods
    assert [text.endswith("Go on.") for text in all_turns(launcher)] == [False, True]
    manager.stop(SESSION)


def test_a_session_that_waits_for_its_first_prompt_is_suspended_and_runs_it_once_later(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = launched(manager, context, prompt=False)
    assert not any("turn_settled" in body for body in records(context, "session.state"))  # no turn was before it
    control_routes.suspend(context, SESSION)
    assert state_of(context) == "suspended"
    body = codex_request(resume_claude_session_id=THREAD)
    body.pop("initial_prompt")
    manager.create(body)
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "prompt_delivering")
    prompted(manager, context, FOLLOW_UP, "Begin.")
    wait_for(lambda: len(records(context, "session.output")) == 1)
    assert [text.endswith("Begin.") for text in all_turns(launcher)] == [True]
    manager.stop(SESSION)


def unit_reaches_its_limit(
    manager: sessions.SessionManager, launcher: SteeredLauncher, fake_system: FakeSystem
) -> dict[str, Any]:
    """`RuntimeMaxSec` ends the unit of the session that waits; the record of its end."""
    fake_system.ends[unit.UNIT_PREFIX + SESSION] = {"runtime_limit": True}
    manager._codex[SESSION].started -= sessions.START_WINDOW_SECONDS  # no early end, which is a failed start
    launcher.transports[-1].close()
    wait_for(lambda: state_of(manager.context) in ("suspended", "failed") and SESSION not in manager._codex)
    return records(manager.context, "session.state")[-1]


def test_a_resumed_session_that_waits_rests_at_its_units_runtime_limit(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """Review 1 of #5501: it waits in `prompt_delivering`, no longer `idle`, and failed `agent_exited` at the limit,
    which also stops its subagents. Nothing of it is lost: its next resume goes on with the conversation."""
    launcher = launched(manager, context)
    control_routes.suspend(context, SESSION)
    resumed(manager, context, limits=ORDERED)
    assert unit_reaches_its_limit(manager, launcher, fake_system)["state"] == "suspended"
    assert "failed" not in states(context)
    fake_system.ends.clear()
    resumed(manager, context, limits=ORDERED)
    prompted(manager, context, FOLLOW_UP, "Go on.")
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert [text.endswith("Go on.") for text in all_turns(launcher)] == [False, True]
    manager.stop(SESSION)


@pytest.mark.parametrize("case", ["without the order", "fresh", "a turn runs"])
def test_every_other_session_fails_at_its_units_runtime_limit(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, case: str
) -> None:
    if case == "fresh":
        launcher = launched(manager, context, prompt=False, limits=ORDERED)
    else:
        launcher = launched(manager, context)
        control_routes.suspend(context, SESSION)
        resumed(manager, context, limits=LIMITS if case == "without the order" else ORDERED)
    if case == "a turn runs":  # its prompt was accepted: the hub repeats the turn (`agent_hub.sessions.recovery`)
        working(manager, context, launcher)
    last = unit_reaches_its_limit(manager, launcher, fake_system)
    assert (last["state"], last["reason"]) == ("failed", "agent_exited")
    assert last["details"]["runtime_limit"] is True


@pytest.mark.parametrize("taken", [False, True])
def test_a_prompt_not_accepted_at_the_runtime_limit_runs_once_after_the_resume(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    monkeypatch: pytest.MonkeyPatch,
    taken: bool,
) -> None:
    """Registered only, or taken by the worker that waits for the tools before the turn: no turn began, so the session
    rests and its subagents go on. Nothing refuses the prompt, so the runner hands it over again with the resume."""
    launcher = launched(manager, context)
    control_routes.suspend(context, SESSION)
    resumed(manager, context, limits=ORDERED)
    if taken:
        with monkeypatch.context() as held:
            held.setattr(orchestrator.Orchestrator, "awaits_tools", lambda *_session: True)
            prompted(manager, context, FOLLOW_UP, "Go on.")
            wait_for(manager._codex[SESSION].prompts.empty)
            last = unit_reaches_its_limit(manager, launcher, fake_system)
    else:
        PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Go on.", None)
        last = unit_reaches_its_limit(manager, launcher, fake_system)
    assert last["state"] == "suspended"
    assert not {"failed", "prompt_refused"} & set(states(context))
    assert prompts.undecided(context.journal, SESSION) == []
    fake_system.ends.clear()
    resumed(manager, context, limits=ORDERED)
    prompted(manager, context, FOLLOW_UP, "Go on.")  # the same prompt ID again
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert [text.endswith("Go on.") for text in all_turns(launcher)] == [False, True]
    manager.stop(SESSION)


def at_its_limit(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, state: str
) -> sessions._CodexRunning:
    """A resumed session in ``state`` whose unit reached its limit; its worker takes nothing from its queue."""
    worker = idle_worker(manager, context)
    worker.start = replace(worker.start, resume=THREAD)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(replace(session, state=state, claude_session_id=THREAD))
    manager._write_meta(SESSION, {**manager._meta(SESSION), "rest_at_limit": True})
    fake_system.ends[unit.UNIT_PREFIX + SESSION] = {"runtime_limit": True}
    worker.started = manager.monotonic() - LIMITS["runtime_max_sec"]
    return worker


@pytest.mark.parametrize("state", ["idle", "prompt_delivering"])
@pytest.mark.parametrize("kind", ["prompt", "compact", "renew"])
@pytest.mark.parametrize("taken", [False, True])
def test_what_a_person_asked_for_is_refused_openly_when_the_session_rests_at_the_limit(
    *,
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    state: str,
    kind: str,
    taken: bool,
) -> None:
    """A text, a shorter and a new conversation, waiting or taken by the worker: none of them is a turn."""
    worker = at_its_limit(manager, context, fake_system, state)
    session = context.state.session(SESSION)
    assert session is not None
    answers: list[Any] = []
    worker.terminal = manager._open_terminal(session, worker)
    assert worker.terminal.submit(Typed(kind, "Typed.", answers.append))
    if taken:
        worker.prompts.get_nowait()
    manager._finish_codex_worker(SESSION, worker, True)
    assert (state_of(context), answers) == ("suspended", [None])
    assert "failed" not in states(context)


@pytest.mark.parametrize("state", ["idle", "prompt_delivering"])
def test_a_rest_at_the_limit_drops_what_waits_and_refuses_only_a_continuation(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, state: str
) -> None:
    """As a pause does: the runner hands a prompt over again, and the hub a continuation."""
    worker = at_its_limit(manager, context, fake_system, state)
    with context.journal.transaction() as db:
        prompts.started(db, SESSION, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION, QUEUED, "Next.", None)
    registry.register(SESSION, FOLLOW_UP, "Go on.", None, 3)
    assert prompts.undecided(context.journal, SESSION) == [QUEUED, FOLLOW_UP]
    manager._finish_codex_worker(SESSION, worker, True)
    assert prompts.undecided(context.journal, SESSION) == []
    found = [body for body in records(context, "session.state") if body["state"] == "prompt_refused"]
    assert [(body["prompt_id"], body["reason"]) for body in found] == [(FOLLOW_UP, "delivery_failed")]
    assert states(context)[-1] == "suspended"


@pytest.mark.parametrize("state", ["idle", "prompt_delivering"])
@pytest.mark.parametrize("reloaded", [False, True])
def test_a_prompt_that_comes_while_a_resting_worker_is_taken_down_is_refused(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, state: str, reloaded: bool
) -> None:
    """Review 2 of #5501: the worker had decided to rest and let go of the lock for the teardown, a registered prompt
    was answered as taken, and the session was suspended with nobody to run it. It is refused as for a session being
    suspended, so the runner hands it over after the resume. A reload that stopped the worker still gets it on."""
    worker = at_its_limit(manager, context, fake_system, state)
    torn_down, prompted_then = threading.Event(), threading.Event()

    def teardown() -> None:
        torn_down.set()
        assert prompted_then.wait(5)

    protocol: Any = SimpleNamespace(teardown=teardown)
    worker.protocol = protocol
    ending = threading.Thread(target=manager._finish_codex_worker, args=(SESSION, worker, True))
    ending.start()
    try:
        assert torn_down.wait(5)
        if reloaded:
            worker.stop.set()
            prompted(manager, context, FOLLOW_UP, "Go on.")
        else:
            PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Go on.", None)
            with pytest.raises(sessions.SessionError, match="state_conflict"):
                manager.submit_codex(SESSION, FOLLOW_UP, "Go on.")
    finally:
        prompted_then.set()
        ending.join(5)
    assert not ending.is_alive()
    assert state_of(context) == (state if reloaded else "suspended")
    assert worker.prompts.qsize() == (1 if reloaded else 0)
    assert prompts.undecided(context.journal, SESSION) == ([FOLLOW_UP] if reloaded else [])


def test_a_pause_interrupts_and_suspends_and_the_waiting_prompt_runs_once_after_the_resume(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """What `agent_runner.billing.pause` and `agent_runner.model.fallback` do with a working session: refused while the
    turn runs, then the interrupt, then the suspend, which comes before the prompt that waited behind the turn."""
    launcher = launched(manager, context)
    working(manager, context, launcher)
    prompted(manager, context, QUEUED, "Next.")
    with pytest.raises(StateError, match="state_conflict"):
        control_routes.suspend(context, SESSION)
    control_routes.interrupt(context, SESSION)
    wait_for(lambda: state_of(context) == "idle")
    control_routes.suspend(context, SESSION)
    assert state_of(context) == "suspended"
    assert "prompt_refused" not in states(context)  # the runner hands the prompt over again
    assert len(ends(context)) == 1  # the first turn's; an interrupt ends a turn without a hook
    assert [text for text in all_turns(launcher) if text.endswith("Next.")] == []
    resumed(manager, context)
    prompted(manager, context, QUEUED, "Next.")  # the same prompt ID again
    wait_for(lambda: len(records(context, "session.output")) == 2)
    wait_for(lambda: state_of(context) == "idle")
    assert len([text for text in all_turns(launcher) if text.endswith("Next.")]) == 1
    manager.stop(SESSION)


def test_an_interrupt_without_a_pause_only_delays_the_waiting_prompt(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delivery, "INTERRUPT_SETTLE_SECONDS", 0.05)
    launcher = launched(manager, context)
    working(manager, context, launcher)
    prompted(manager, context, QUEUED, "Next.")
    control_routes.interrupt(context, SESSION)
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert turns(launcher)[-1] == "Next."
    assert manager._codex[SESSION].settle_until is None
    manager.stop(SESSION)


def idle_worker(manager: sessions.SessionManager, context: ControlContext) -> sessions._CodexRunning:
    """An idle session whose worker takes nothing from its queue."""
    enable(manager, ThreadLauncher())
    body = codex_request()
    body.pop("initial_prompt")
    manager.create(body)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(replace(session, state="idle"))
    worker = sessions._CodexRunning(manager._starts[SESSION], [], {})
    manager._codex[SESSION] = worker
    return worker


def refused(manager: sessions.SessionManager) -> bool:
    try:
        manager.suspend_piped(SESSION)
    except sessions.SessionError as error:
        return error.code == "state_conflict"
    return False


def test_a_reload_while_an_interrupt_settles_leaves_the_pause_its_turn(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5156: the next worker got the prompts - one the old worker had taken, one from its queue - without
    the rest of the deadline, so the first one began a turn and the pause that followed the interrupt was refused."""
    monkeypatch.setattr(delivery, "INTERRUPT_SETTLE_SECONDS", 60)
    launcher = launched(manager, context)
    working(manager, context, launcher)
    prompted(manager, context, QUEUED, "Taken.")
    prompted(manager, context, HANDED, "Drained.")
    control_routes.interrupt(context, SESSION)
    old = manager._codex[SESSION]
    wait_for(lambda: state_of(context) == "idle" and old.prompts.qsize() == 1)
    assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
    current = manager._codex[SESSION]
    assert current is not old
    assert current.settle_until == old.settle_until is not None
    wait_for(lambda: current.protocol is not None and current.prompts.qsize() == 1)  # it holds the first one again
    control_routes.suspend(context, SESSION)
    assert state_of(context) == "suspended"
    assert [text for text in all_turns(launcher) if text.endswith(("Taken.", "Drained."))] == []
    resumed(manager, context)
    prompted(manager, context, QUEUED, "Taken.")  # the runner hands both over again
    prompted(manager, context, HANDED, "Drained.")
    wait_for(lambda: len(records(context, "session.output")) == 3)
    assert [text.split()[-1] for text in all_turns(launcher)][-2:] == ["Taken.", "Drained."]
    manager.stop(SESSION)


def typed_in(
    manager: sessions.SessionManager, context: ControlContext, worker: sessions._CodexRunning, answers: list[Any]
) -> bool:
    """A person types a text in the terminal of ``worker``; whether the terminal says that it was taken."""
    session = context.state.session(SESSION)
    assert session is not None
    worker.terminal = worker.terminal or manager._open_terminal(session, worker)
    return worker.terminal.submit(Typed("prompt", "Typed.", answers.append))


class Gated(queue.Queue[tuple[str, str] | Typed | None]):
    """A queue whose ``put`` of a typed text waits: the moment between the worker's stop check and the queueing."""

    def __init__(self) -> None:
        super().__init__()
        self.reached, self.go = threading.Event(), threading.Event()

    def put(self, item: tuple[str, str] | Typed | None, block: bool = True, timeout: float | None = None) -> None:
        if isinstance(item, Typed):
            self.reached.set()
            assert self.go.wait(5)
        super().put(item, block, timeout)


class Watched:
    """The manager's lock; ``waits`` is set when a thread finds it held by another one."""

    def __init__(self, lock: Any, waits: threading.Event) -> None:
        self.lock, self.waits = lock, waits

    def __enter__(self) -> None:
        if not self.lock.acquire(blocking=False):
            self.waits.set()
            self.lock.acquire()

    def __exit__(self, *_error: object) -> None:
        self.lock.release()


@pytest.mark.parametrize("settling", [False, True])
def test_a_text_typed_while_a_suspend_begins_is_queued_before_it_or_refused(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, settling: bool
) -> None:
    """Review 2 of #5156: the terminal passed the stop check, the suspend saw an empty queue and stopped the worker, and
    the text was queued behind the stop mark and answered as taken. Nobody has another copy of it. The text is queued
    here once the suspend is through or waits for the lock."""
    worker = idle_worker(manager, context)
    gated = worker.prompts = Gated()
    if settling:
        worker.settle_until = manager.monotonic() + 60
    answers, taken, suspends = list[Any](), list[bool](), list[bool]()
    monkeypatch.setattr(manager, "_lock", Watched(manager._lock, gated.go))

    def suspend() -> None:
        suspends.append(not refused(manager))
        gated.go.set()

    typing = threading.Thread(target=lambda: taken.append(typed_in(manager, context, worker, answers)))
    typing.start()
    assert gated.reached.wait(5)
    suspending = threading.Thread(target=suspend)
    suspending.start()
    typing.join(5)
    suspending.join(5)
    assert taken == [True]
    assert suspends == [settling]
    assert answers == ([None] if settling else [])
    assert state_of(context) == ("suspended" if settling else "idle")
    assert typed_in(manager, context, worker, answers) is not settling  # and after it: refused at once
    manager._codex.pop(SESSION, None)


@pytest.mark.parametrize("settling", [False, True])
def test_a_typed_text_the_worker_holds_is_run_or_refused_openly(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch, settling: bool
) -> None:
    """Review 2 of #5156: the worker had taken the text and waited for the tools while the session was still ``idle``,
    so the suspend closed the terminal under it. Only a pause after an interrupt comes first, and says so."""
    launcher = launched(manager, context)
    worker = manager._codex[SESSION]
    held, go = threading.Event(), threading.Event()
    answers, told = list[Any](), list[list[Any]]()

    def listed(*_running: Any) -> bool:
        held.set()
        return go.wait(5)

    protocol = worker.protocol
    assert protocol is not None
    teardown = protocol.teardown

    def torn_down() -> None:
        told.append(list(answers))  # what the terminal heard before its connections close
        go.set()
        teardown()

    monkeypatch.setattr(protocol, "teardown", torn_down)
    monkeypatch.setattr(manager, "_orchestrator_listed", listed)
    assert typed_in(manager, context, worker, answers)
    assert held.wait(5)
    assert worker.prompts.empty()
    if settling:
        worker.settle_until = manager.monotonic() + 60
    assert refused(manager) is not settling
    if settling:
        assert (state_of(context), answers) == ("suspended", [None])
        assert told[0] == [None]
        assert "Typed." not in all_turns(launcher)
        return
    assert (state_of(context), answers) == ("idle", [])
    go.set()
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert turns(launcher)[-1] == "Typed."
    assert [set(answer) for answer in answers] == [{"turn"}]
    wait_for(lambda: state_of(context) == "idle" and not worker.typed)
    assert not refused(manager)
    assert state_of(context) == "suspended"


def test_a_suspend_is_refused_while_something_waits_for_the_worker(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    worker = idle_worker(manager, context)
    worker.queued.add(QUEUED)
    assert refused(manager)
    worker.queued.clear()
    assert typed_in(manager, context, worker, [])
    assert refused(manager)
    waiting = worker.prompts.get_nowait()
    assert isinstance(waiting, Typed)
    assert refused(manager)  # taken, and not decided yet
    waiting.done(None)
    manager._deferred[SESSION] = (FOLLOW_UP, "The initial prompt.")
    assert refused(manager)
    manager._deferred_file_write(SESSION, manager._deferred.pop(SESSION))
    assert refused(manager)
    Path(manager._deferred_file(SESSION)).unlink()
    manager._stopping.add(SESSION)
    assert refused(manager)
    with pytest.raises(sessions.SessionError, match="state_conflict"):
        manager.submit_codex(SESSION, QUEUED, "Next.")  # its worker takes none any more
    manager._stopping.discard(SESSION)
    del manager._codex[SESSION]
    assert refused(manager)  # a reload, or the worker ended
    manager._codex[SESSION] = worker
    assert not worker.stop.is_set()
    assert not refused(manager)
    assert state_of(context) == "suspended"


def test_a_pause_drops_what_waits_and_refuses_only_a_continuation(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    worker = idle_worker(manager, context)
    with context.journal.transaction() as db:
        prompts.started(db, SESSION, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION, QUEUED, "Next.", None)
    registry.register(SESSION, FOLLOW_UP, "Go on.", None, 3)
    worker.queued.update((QUEUED, FOLLOW_UP))
    answers: list[Any] = []
    assert typed_in(manager, context, worker, answers)
    worker.settle_until = manager.monotonic() + 60
    manager.suspend_piped(SESSION)
    assert answers == [None]  # no one else has a copy of it: the terminal is told
    found = [body for body in records(context, "session.state") if body["state"] == "prompt_refused"]
    assert [(body["prompt_id"], body["reason"]) for body in found] == [(FOLLOW_UP, "delivery_failed")]
    with context.journal.transaction() as db:
        assert not prompts.withdraw(db, SESSION, QUEUED)  # withdrawn already
    assert worker.stop.is_set()


@pytest.mark.parametrize("end", ["pause", "stop"])
def test_everything_asked_for_in_the_terminal_is_answered_once(
    manager: sessions.SessionManager, context: ControlContext, end: str
) -> None:
    """A pause after an interrupt and a stop come before what waits: a text, a shorter and a new conversation."""
    worker = idle_worker(manager, context)
    session = context.state.session(SESSION)
    assert session is not None
    terminal = manager._open_terminal(session, worker)
    answers: list[tuple[str, Any]] = []

    def asked(kind: str) -> bool:
        return terminal.submit(Typed(kind, "", lambda answer: answers.append((kind, answer))))

    assert [asked(kind) for kind in ("prompt", "compact", "renew")] == [True] * 3
    waiting = [worker.prompts.get_nowait() for _ in range(3)]  # its worker has just taken them
    if end == "pause":
        worker.settle_until = manager.monotonic() + 60
        manager.suspend_piped(SESSION)
    else:
        manager.stop(SESSION)
    assert answers == [("prompt", None), ("compact", None), ("renew", None)]
    for typed in waiting:
        assert isinstance(typed, Typed)
        typed.done({"turn": {}})  # too late
    assert len(answers) == 3
    assert not asked("compact")


def test_the_third_program_is_never_suspended(manager: sessions.SessionManager, context: ControlContext) -> None:
    third.enable(manager, third.FakeLauncher())
    manager.create(third.agy_request())
    assert manager.start(SESSION) is True
    wait_for(lambda: state_of(context) == "idle")
    with pytest.raises(sessions.SessionError, match="state_conflict"):
        control_routes.suspend(context, SESSION)
    assert state_of(context) == "idle"
    manager.stop(SESSION)


@pytest.mark.parametrize("program", ["second", "third"])
@pytest.mark.parametrize("taken", [True, False])
def test_an_interrupt_holds_the_next_prompt_only_where_a_suspend_can_follow(
    manager: sessions.SessionManager, context: ControlContext, program: str, taken: bool
) -> None:
    """An interrupt the program refuses leaves what was noted before."""
    if program == "second":
        enable(manager, ThreadLauncher())
    else:
        third.enable(manager, third.FakeLauncher())
    manager.create(codex_request() if program == "second" else third.agy_request())
    worker = sessions._CodexRunning(manager._starts[SESSION], [], {})
    protocol: Any = SimpleNamespace(interrupt=lambda: SimpleNamespace(failure=None if taken else "refused"))
    worker.protocol = protocol
    manager._codex[SESSION] = worker
    if taken:
        manager.interrupt_codex(SESSION)
    else:
        with pytest.raises(sessions.SessionError, match="state_conflict"):
            manager.interrupt_codex(SESSION)
    del manager._codex[SESSION]
    assert (worker.settle_until is not None) is (taken and program == "second")


@pytest.mark.parametrize("cleared", [True, False])
def test_a_refused_interrupt_takes_back_only_its_own_note(
    manager: sessions.SessionManager, context: ControlContext, cleared: bool
) -> None:
    """A prompt accepted while the program was asked has cleared the field: the older note does not come back."""
    worker = idle_worker(manager, context)
    worker.settle_until = 7.0

    def refuses() -> SimpleNamespace:
        if cleared:
            worker.settle_until = None
        return SimpleNamespace(failure="refused")

    protocol: Any = SimpleNamespace(interrupt=refuses)
    worker.protocol = protocol
    with pytest.raises(sessions.SessionError, match="state_conflict"):
        manager.interrupt_codex(SESSION)
    del manager._codex[SESSION]
    assert worker.settle_until == (None if cleared else 7.0)


def test_a_used_up_subscription_ends_the_turn_idle_and_the_next_turn_runs(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    launcher = launched(manager, context)
    launcher.transports[-1].behave = {"codexErrorInfo": "usageLimitExceeded"}
    prompted(manager, context, FOLLOW_UP, "Work.")
    wait_for(lambda: len(ends(context)) == 2 and state_of(context) == "idle")
    last = records(context, "session.state")[-1]
    assert (last["state"], last["stop_error"], last["claude_session_id"]) == ("idle", "rate_limit", THREAD)
    assert ends(context) == [{"event": event, "decision": "none"} for event in ("Stop", "StopFailure")]
    # nothing is left that a restarted control process would run again
    wait_for(lambda: not Path(manager._turn_file(SESSION)).exists())
    assert manager._deferred_file_read(SESSION) is None
    found, _ = context.journal.read(after=0, limit=1000)
    assert PRIVATE not in json.dumps(found)
    launcher.transports[-1].behave = None
    prompted(manager, context, QUEUED, "Go on.")
    wait_for(lambda: len(records(context, "session.output")) == 2)
    wait_for(lambda: state_of(context) == "idle")
    assert turns(launcher)[1:] == ["Work.", "Go on."]
    assert "stop_error" not in records(context, "session.state")[-1]
    assert ends(context)[-1]["event"] == "Stop"  # the newest end is the one the runner reads
    manager.stop(SESSION)


def test_a_broken_protocol_still_fails_the_session(manager: sessions.SessionManager, context: ControlContext) -> None:
    launcher = launched(manager, context)
    launcher.transports[-1].behave = "broken"
    prompted(manager, context, FOLLOW_UP, "Work.")
    wait_for(lambda: state_of(context) == "failed")
    last = records(context, "session.state")[-1]
    assert last["reason"] in ("agent_exited", "agent_start_failed")  # the fake program ended within its start window
    assert "stop_error" not in last
    assert [body["event"] for body in ends(context)] == ["Stop"]
