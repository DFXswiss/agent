"""U-GST-sessions (ADR-320 section 4): a main session whose agent resumed its conversation and waits in its terminal
without a prompt (``SessionManager.waits_resumed``) - the state a wake without input (``terminal_wake``,
``telegram_wake``, ``platform_wake``) leaves, also after a move to another VM - and the reload of such a session's agent
with the orchestrator's second MCP server. A true start, a resume with a prompt of its own and every other state are
never it.

The integration case at the end runs the real session manager, the real move ``agent_starting`` ->
``prompt_delivering`` of the delivery watcher and the real orchestrator with a fake agent tool: the session is restored
on a new VM after a wake without input, the hub-ordered import of its claimed orchestrator succeeds, the agent is
reloaded with the second server, and the first Telegram text becomes exactly one prompt."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import delivery, orchestrator, sessions
from agent_guest.control import ControlContext
from agent_guest.orchestrator import Orchestrator, OrchestratorError
from agent_guest.prompts import PromptRegistry
from tests.platform.guest.orchestrator.conftest import PAIRING_ID, FakeTool
from tests.platform.guest.sessions.conftest import (
    LIMITS,
    PROMPT_ID,
    RESUME,
    SESSION,
    FakeSystem,
    TmuxRunner,
    request,
)
from tests.platform.guest.sessions.test_restart import AT_LIMIT, ORDERED, UNIT, records, wait_for

CONFIG = orchestrator.MCP_CONFIG
TASK_ID = "0193000a-0000-7000-8000-00000000000e"
TELEGRAM_ID = "0193000a-0000-7000-8000-0000000000a1"
ANSWER = {"event_id": TELEGRAM_ID, "scope_seq": 3, "session_id": SESSION}
STATE = {"pairing_id": PAIRING_ID, "files": {"state.json": "e30", "keys/agent.key": "a2V5"}}


def set_session(context: ControlContext, **changes: Any) -> None:
    current = context.state.session(SESSION)
    assert current is not None
    context.state.save_session(dataclasses.replace(current, **changes))


def state(context: ControlContext) -> str:
    current = context.state.session(SESSION)
    assert current is not None
    return current.state


def meta(session_paths: sessions.Paths) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(Path(session_paths.meta_dir, f"{SESSION}.json").read_text())
    return value


def ready(context: ControlContext) -> None:
    """The delivery watcher's own move ``agent_starting`` -> ``prompt_delivering`` (TUI up, tools listed)."""
    assert delivery.Delivery(context, pane=None)._delivering(SESSION)  # type: ignore[arg-type]
    assert state(context) == "prompt_delivering"


def resumed_start(manager: sessions.SessionManager, context: ControlContext, **changes: Any) -> None:
    """A resume of the conversation `RESUME`: a wake without input carries no prompt of its own - the runner's request
    has no `initial_prompt`, unlike `request` of the conftest, which names one by default -, unless `changes` name
    one."""
    body = request(resume_claude_session_id=RESUME, **changes)
    if "initial_prompt" not in changes:
        body.pop("initial_prompt")
    manager.create(body)
    assert manager.start(SESSION)
    ready(context)


# -- the predicate ------------------------------------------------------------------------------------------------


def test_a_resumed_session_waiting_in_its_terminal_waits_resumed(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    resumed_start(manager, context)
    assert meta(session_paths)["run"]["resumed"] is True
    assert manager.waits_resumed(SESSION)
    for other in ("idle", "working", "agent_starting", "suspended", "stopped"):
        set_session(context, state=other)
        assert not manager.waits_resumed(SESSION), other
    set_session(context, state="prompt_delivering", claude_session_id=None)
    assert not manager.waits_resumed(SESSION)  # no conversation known
    assert not manager.waits_resumed("01a1ee56-5e00-7003-8f1b-000000000000")  # unknown


def test_a_true_start_never_waits_resumed(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    assert manager.start(SESSION)
    ready(context)
    assert meta(session_paths)["run"]["resumed"] is False
    assert not manager.waits_resumed(SESSION)
    set_session(context, claude_session_id=RESUME)  # the transcript of a true start appeared: still no resume
    assert not manager.waits_resumed(SESSION)


def test_a_resume_with_a_prompt_of_its_own_never_waits_resumed(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    resumed_start(manager, context, initial_prompt={"prompt_id": PROMPT_ID, "text": "go on"})
    assert not manager.waits_resumed(SESSION)


def test_the_mark_survives_a_restart_of_the_control_process_and_a_broken_meta_is_no_mark(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    resumed_start(manager, context)
    again = sessions.SessionManager(
        context=context,
        system=manager.system,
        tmux=manager.tmux,
        driver=manager.driver,
        paths=manager.paths,
        interpreter=manager.interpreter,
        exec_paths=manager.exec_paths,
    )
    assert again.waits_resumed(SESSION)
    for broken in ("broken", {"resumed": "yes"}, {}):
        value = meta(session_paths)
        value["run"] = broken
        Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
        assert not again.waits_resumed(SESSION)
    value = meta(session_paths)
    value["run"] = {"resumed": True, "deferred_prompt_id": None}
    value["program"] = "no-such-program"
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
    assert not again.waits_resumed(SESSION)  # an unknown program is no runtime of this guest


def fresh_start(manager: sessions.SessionManager, context: ControlContext, **changes: Any) -> None:
    """A start without a resume and without a prompt: a moved hosted orchestrator, its prompt held."""
    body = request(**changes)
    body.pop("initial_prompt")
    manager.create(body)
    assert manager.start(SESSION)
    ready(context)


def test_only_a_new_conversation_without_a_prompt_waits_fresh(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    assert not manager.waits_fresh(SESSION)  # unknown
    fresh_start(manager, context)
    assert manager.waits_fresh(SESSION)
    assert not manager.waits_resumed(SESSION)
    for other in ("idle", "working", "agent_starting", "suspended", "stopped"):
        set_session(context, state=other)
        assert not manager.waits_fresh(SESSION), other
    set_session(context, state="prompt_delivering")
    run = {"resumed": False, "deferred_prompt_id": None}
    for broken in ("broken", {}, {**run, "resumed": True}, {**run, "deferred_prompt_id": PROMPT_ID}):
        value = meta(session_paths)
        value["run"] = broken
        Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
        assert not manager.waits_fresh(SESSION)
    value = {**meta(session_paths), "run": run, "program": "no-such-program"}
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
    assert not manager.waits_fresh(SESSION)


@pytest.mark.parametrize("resume", [False, True])
def test_a_session_with_a_prompt_of_its_own_never_waits_fresh(
    manager: sessions.SessionManager, context: ControlContext, resume: bool
) -> None:
    if resume:
        resumed_start(manager, context)
    else:
        manager.create(request())
        assert manager.start(SESSION)
        ready(context)
    assert not manager.waits_fresh(SESSION)


# -- the unit's runtime limit -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "end"),
    [
        ("resumed", ("suspended", None)),
        ("without the order", ("failed", "agent_exited")),
        ("fresh", ("failed", "agent_exited")),
        ("a prompt on its way", ("failed", "agent_exited")),
    ],
)
def test_only_a_resumed_session_without_a_prompt_rests_at_its_units_runtime_limit(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    case: str,
    end: tuple[str, str | None],
) -> None:
    """As `idle` does (`test_restart.py`) and as the second program does (`test_piped_suspend.py`)."""
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    start = fresh_start if case == "fresh" else resumed_start
    start(manager, context, limits=LIMITS if case == "without the order" else ORDERED)
    if case == "a prompt on its way":
        PromptRegistry(context.journal, context.state).register(SESSION, PROMPT_ID, "go on")
    fake_system.ends[UNIT] = dict(AT_LIMIT)
    clock[0] += 28800
    Path(manager._running[SESSION].status_file).write_text("143\n")
    wait_for(lambda: SESSION not in manager._running and UNIT in fake_system.stopped)
    last = records(context)[-1]
    assert (last["state"], last.get("reason")) == end
    assert state(context) == end[0]


# -- the reload -----------------------------------------------------------------------------------------------------


def test_reload_takes_a_resumed_session_waiting_in_its_terminal(
    manager: sessions.SessionManager,
    context: ControlContext,
    tmux_runner: TmuxRunner,
    session_paths: sessions.Paths,
) -> None:
    resumed_start(manager, context)
    first = context.state.session(SESSION)
    assert manager.reload(SESSION, (CONFIG,), orchestrator.SENTENCE)
    second = context.state.session(SESSION)
    assert first is not None
    assert second is not None
    assert second.state == "prompt_delivering"  # nothing journaled: it still waits for its first prompt
    assert second.token_sha256 != first.token_sha256
    assert tmux_runner.subcommands().count("new-session") == 2
    run = manager._running[SESSION].start
    assert run is not None
    assert (run.resume, run.mcp_configs) == (RESUME, (CONFIG,))
    assert meta(session_paths)["run"]["resumed"] is True  # the reload is a resume as well
    assert manager.waits_resumed(SESSION)


def test_reload_never_takes_a_true_start_waiting_for_its_first_prompt(
    manager: sessions.SessionManager, context: ControlContext, tmux_runner: TmuxRunner
) -> None:
    manager.create(request())
    assert manager.start(SESSION)
    ready(context)
    set_session(context, claude_session_id=RESUME)
    assert not manager.reload(SESSION, (CONFIG,), orchestrator.SENTENCE)
    assert tmux_runner.subcommands().count("new-session") == 1


def test_reload_runs_a_new_conversation_without_a_prompt_again_as_it_started(
    manager: sessions.SessionManager, context: ControlContext, tmux_runner: TmuxRunner
) -> None:
    fresh_start(manager, context)
    first = context.state.session(SESSION)
    assert manager.reload(SESSION, (CONFIG,), orchestrator.SENTENCE)
    second = context.state.session(SESSION)
    assert first is not None
    assert second is not None
    assert second.state == "prompt_delivering"
    assert second.token_sha256 != first.token_sha256
    assert tmux_runner.subcommands().count("new-session") == 2
    run = manager._running[SESSION].start
    assert run is not None
    assert (run.resume, run.mcp_configs) == (None, (CONFIG,))  # nothing to resume
    assert manager.waits_fresh(SESSION)


# -- integration: a wake without input after a move, then the first Telegram text ------------------------------------


@pytest.fixture
def orch(context: ControlContext, manager: sessions.SessionManager) -> Orchestrator:
    """The real orchestrator over the installed session manager (its default ``depth``, ``task``, ``waits_resumed``
    and ``reload``), with a fake agent tool and a synchronous background."""
    tool = FakeTool(answers={"telegram-prompt --session": {"ok": True, **ANSWER}})
    created = Orchestrator(context, tool, spawn=lambda target: target(), sleep=lambda seconds: None)
    return orchestrator.install(context, created)


def test_a_wake_after_a_move_restores_the_orchestrator_and_takes_the_first_telegram_text_once(
    manager: sessions.SessionManager,
    context: ControlContext,
    tmux_runner: TmuxRunner,
    session_paths: sessions.Paths,
    orch: Orchestrator,
) -> None:
    tool = orch.tool
    assert isinstance(tool, FakeTool)
    # the new VM: the runner restores the woken session with its conversation and no prompt (`telegram_wake`)
    resumed_start(manager, context)
    assert orch.record() is None
    # before the hub-ordered restore: no orchestrator here, the Telegram text is refused and kept by the runner
    with pytest.raises(OrchestratorError) as before:
        orch.telegram(SESSION, "hello", TELEGRAM_ID)
    assert before.value.code == "not_found"
    # the hub orders the restore: the guest takes the claimed orchestrator although no turn ran yet
    orch.import_state(SESSION, STATE)
    record = orch.record()
    assert record is not None
    assert (record.session_id, record.phase, record.pairing_id) == (SESSION, "claimed", PAIRING_ID)
    assert tool.files == STATE["files"]
    assert tool.serving
    # reloaded at once with the second server (no turn would ever end to make it idle), still waiting for its prompt
    assert tmux_runner.subcommands().count("new-session") == 2
    run = manager._running[SESSION].start
    assert run is not None
    assert run.mcp_configs == (CONFIG,)
    assert state(context) == "prompt_delivering"
    assert orch.mcp_socket(SESSION) == str(context.config.orch_mcp_socket)
    # the next automatic restore is the same orchestrator again: unchanged, no second reload
    orch.import_state(SESSION, STATE)
    assert tmux_runner.subcommands().count("new-session") == 2
    # the first Telegram text becomes exactly one prompt of the orchestrator's task
    assert orch.telegram(SESSION, "hello", TELEGRAM_ID) == ANSWER
    telegram = [given for given in tool.inputs if given.get("prompt_id") == TELEGRAM_ID]
    sent = {"session_id": SESSION, "task_id": manager.task_id(SESSION), "text": "hello", "prompt_id": TELEGRAM_ID}
    assert telegram == [sent]
    assert sent["task_id"] is not None
    # a repeat after a lost answer: the hub holds that prompt already, nothing is sent twice
    tool.fail["telegram-prompt --session"] = "prompt_taken"
    with pytest.raises(OrchestratorError) as repeat:
        orch.telegram(SESSION, "hello", TELEGRAM_ID)
    assert (repeat.value.code, repeat.value.cause) == ("id_conflict", "prompt_taken")
    # the prompt runs its turn and the session goes on as ever
    set_session(context, state="working")
    assert orch.mcp_socket(SESSION) == str(context.config.orch_mcp_socket)
    set_session(context, state="idle")
    assert orch.record() == record


def test_a_move_without_a_checkpoint_types_the_first_prompt_only_with_the_tools(
    manager: sessions.SessionManager, context: ControlContext, tmux_runner: TmuxRunner, orch: Orchestrator
) -> None:
    """The production case of 2026-12-26 with the real session manager: a new conversation waits on the new VM, the
    import is taken, the agent runs again with the second server, and the first prompt waits for that run's listing."""
    fresh_start(manager, context)
    before = context.state.session(SESSION)
    orch.import_state(SESSION, STATE)
    assert tmux_runner.subcommands().count("new-session") == 2
    run = manager._running[SESSION].start
    assert run is not None
    assert run.mcp_configs == (CONFIG,)
    current = context.state.session(SESSION)
    assert before is not None
    assert current is not None
    orch.tools_listed(SESSION, before.token_sha256)
    assert orch.awaits_tools(SESSION)
    orch.tools_listed(SESSION, current.token_sha256)
    assert not orch.awaits_tools(SESSION)
    assert orch.mcp_socket(SESSION) == str(context.config.orch_mcp_socket)
