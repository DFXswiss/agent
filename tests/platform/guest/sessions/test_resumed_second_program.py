"""A resumed session of the second program that waits for a prompt reports `idle`, and its readers rely on it: the check
of the hosted orchestrator at the start of the control process, which runs before the sessions are attached again; the
end at the unit's runtime limit, also after a reload or a restart on a conversation that has had no turn; and the
runner, which closes the start window of a restored checkpoint with it.

The guest is the real session manager over the scripted program of `test_piped_suspend.py`; the runner's observer reads
the records it really wrote."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import orchestrator, sessions
from agent_guest.codex_terminal import Typed
from agent_guest.control import ControlContext, run_startup, startup_hooks
from agent_guest.control_routes import control as control_routes
from agent_guest.control_routes import orchestrator as orchestrator_routes
from agent_guest.control_routes import sessions as session_routes
from agent_guest.orchestrator import Orchestrator
from agent_runner.contexts import restore, store
from tests.platform.guest.orchestrator.conftest import FakeTool
from tests.platform.guest.sessions.conftest import SESSION, TASK, FakeSystem
from tests.platform.guest.sessions.test_codex_lifecycle import FOLLOW_UP, records, state_of, wait_for
from tests.platform.guest.sessions.test_codex_session_kinds import (
    RENEWED,
    SENTENCE,
    STATE,
    relay_upstream,  # noqa: F401 - the same stand-ins for every test of this module
    restarted,
    rollouts_of_this_user,  # noqa: F401
)
from tests.platform.guest.sessions.test_piped_suspend import (
    ORDERED,
    SteeredLauncher,
    all_turns,
    launched,
    prompted,
    resumed,
    unit_reaches_its_limit,
)


def hosting(context: ControlContext) -> tuple[Orchestrator, list[Callable[[], None]]]:
    """The orchestrator of one control process with a fake agent tool, and its background, which waits in the list."""
    pending: list[Callable[[], None]] = []
    made = Orchestrator(context, FakeTool(), spawn=pending.append, sleep=lambda _seconds: None)
    return orchestrator.install(context, made), pending


def connected(manager: sessions.SessionManager, launcher: SteeredLauncher, processes: int) -> None:
    """The worker of the session's ``processes``-th program opened its conversation."""

    def opened() -> bool:
        running = manager._codex.get(SESSION)
        asked = [value.get("method") for value in launcher.requests()]
        return (
            len(launcher.processes) == processes
            and running is not None
            and running.protocol is not None
            and bool({"thread/start", "thread/resume"} & set(asked))
        )

    wait_for(opened)


def test_a_restart_keeps_the_claimed_orchestrator_of_a_resumed_session_that_waits(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """The start-up hooks in their real order: the orchestrator's check reads the state while no worker of the session
    is attached yet."""
    launcher = launched(manager, context)
    control_routes.suspend(context, SESSION)
    resumed(manager, context)
    before, _ = hosting(context)
    before.import_state(SESSION, STATE)
    record = before.record()
    assert record is not None
    assert record.phase == "claimed"

    again = restarted(manager, launcher)
    after, _ = hosting(context)
    wanted = (orchestrator_routes.__name__, session_routes.__name__)
    hooks = [hook for hook in startup_hooks() if hook[0] in wanted]
    assert [name for name, _ in hooks] == list(wanted)  # the check comes first
    run_startup(context, hooks)
    assert after.record() == record
    assert after.tool.stops == 0  # type: ignore[attr-defined]
    assert state_of(context) == "idle"
    connected(again, launcher, 3)
    prompted(again, context, FOLLOW_UP, "Go on.")
    wait_for(lambda: len(records(context, "session.output")) == 2)
    assert [text.endswith("Go on.") for text in all_turns(launcher)] == [False, True]
    again.stop(SESSION)


def begun_anew(manager: sessions.SessionManager, context: ControlContext, launcher: SteeredLauncher) -> None:
    """The person begins a new conversation in the terminal of the session that waits; it has had no turn."""
    launcher.transports[-1].fresh = RENEWED
    terminal = manager._codex[SESSION].terminal
    assert terminal is not None
    answers: list[Any] = []
    assert terminal.submit(Typed("renew", "", answers.append))
    wait_for(lambda: bool(answers))
    session = context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == RENEWED
    assert not manager._codex_has_rollout(session)


@pytest.mark.parametrize("replaced", ["not at all", "by a reload", "by a restart"])
def test_a_resumed_session_on_a_conversation_without_a_turn_rests_at_its_units_runtime_limit(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, replaced: str
) -> None:
    """Its next unit opens a new conversation, because the program resumes none without a turn: nothing of the worker
    says any more that the session was resumed, only its state does."""
    launcher = launched(manager, context)
    control_routes.suspend(context, SESSION)
    resumed(manager, context, limits=ORDERED)
    begun_anew(manager, context, launcher)
    current, processes = manager, 2
    if replaced == "by a reload":
        assert manager.reload(SESSION, (orchestrator.MCP_CONFIG,), SENTENCE) is True
        processes = 3
    elif replaced == "by a restart":
        current, processes = restarted(manager, launcher), 3
        assert current.reattach() == {SESSION: "resumed"}
    connected(current, launcher, processes)
    assert state_of(context) == "idle"
    assert unit_reaches_its_limit(current, launcher, fake_system)["state"] == "suspended"


def test_the_ready_report_of_a_resume_closes_the_start_window_of_its_checkpoint(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later failure of the session does not mark the checkpoint it was restored from as one that does not start."""
    launched(manager, context)
    control_routes.suspend(context, SESSION)
    known = len(records(context, "session.state"))
    resumed(manager, context)
    window = {"open": True}

    async def no_audit(*_asked: Any) -> None:
        return None

    async def started(*_asked: Any) -> None:
        window["open"] = False

    async def failed(*_asked: Any) -> bool:
        return window["open"]

    monkeypatch.setattr(store, "take_restore_audit", no_audit)
    monkeypatch.setattr(store, "mark_restore_started", started)
    monkeypatch.setattr(store, "mark_restore_failed", failed)
    session: Any = SimpleNamespace(id=SESSION, task_id=TASK)

    def told(body: dict[str, Any]) -> str | None:
        return asyncio.run(restore.observe(None, None, session, body))

    failure = {"state": "failed", "reason": "sandbox_failed"}
    assert told(failure) == "failed"  # the window is open until the agent is ready
    assert [told(body) for body in records(context, "session.state")[known:]][-1] == "started"
    assert told(failure) is None
    manager.stop(SESSION)
