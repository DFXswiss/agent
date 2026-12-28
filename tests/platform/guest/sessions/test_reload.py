"""U-GST-sessions: the reload of an idle session's agent with the main orchestrator's second MCP server (05-runner.md
section 17.5): ``--resume`` of its conversation, the further ``--mcp-config``, a new token, the notice sentence once,
nothing journaled; and every case in which there is nothing to reload."""

from __future__ import annotations

import dataclasses
import json
import types
from pathlib import Path
from typing import Any

import pytest

from agent_guest import harness, orchestrator, registry, sessions
from agent_guest.control import ControlContext
from agent_guest.journal import canonical
from tests.platform.guest.sessions.conftest import RESUME, SESSION, FakeSystem, TmuxRunner, request

CONFIG = "/opt/agent-guest/mcp-orchestrator.json"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f0e"
PAIRING_ID = "0193000a-0000-7000-8000-00000000000b"
SENTENCE = "You are now the user's main orchestrator."


def set_session(context: ControlContext, **changes: Any) -> None:
    current = context.state.session(SESSION)
    assert current is not None
    context.state.save_session(dataclasses.replace(current, **changes))


def launched_argv(session_paths: sessions.Paths) -> list[str]:
    launch = json.loads(Path(session_paths.launch_dir, f"{SESSION}.json").read_text())
    argv: list[str] = launch["argv"]
    return argv


def meta(session_paths: sessions.Paths) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(Path(session_paths.meta_dir, f"{SESSION}.json").read_text())
    return value


def started_idle(manager: sessions.SessionManager, context: ControlContext) -> None:
    manager.create(request())
    assert manager.start(SESSION)
    set_session(context, state="idle", claude_session_id=RESUME)


def test_reload_resumes_the_conversation_with_the_second_server(
    manager: sessions.SessionManager,
    context: ControlContext,
    tmux_runner: TmuxRunner,
    session_paths: sessions.Paths,
    fake_system: FakeSystem,
) -> None:
    events: list[str] = []
    module = types.ModuleType("agent_guest.control_routes.fake_reload_events")
    module.SESSION_EVENTS = {  # type: ignore[attr-defined]
        "agent_starting": lambda ctx, sid: events.append("agent_starting"),
        "agent_ended": lambda ctx, sid: events.append("agent_ended"),
    }
    started_idle(manager, context)
    first = context.state.session(SESSION)
    assert first is not None
    first_run = manager._running[SESSION]
    original = registry.modules
    try:
        registry.modules = lambda package: [*original(package), module]
        assert sessions.reload_session(context, SESSION, (CONFIG,), SENTENCE)
    finally:
        registry.modules = original
    assert events == ["agent_ended", "agent_starting"]
    second = context.state.session(SESSION)
    assert second is not None
    assert second.token_sha256 != first.token_sha256
    assert second.state == "idle"
    assert first_run.stopped
    assert f"agent-session-{SESSION}" in fake_system.stopped
    assert tmux_runner.subcommands().count("new-session") == 2
    run = manager._running[SESSION].start
    assert run is not None
    assert (run.resume, run.mcp_configs) == (RESUME, (CONFIG,))
    assert meta(session_paths)["notice"]["sentences"] == [SENTENCE]
    assert manager.take_notice(SESSION) == harness.NOTICE_PREFIX + SENTENCE


def test_reload_adds_the_sentence_to_a_pending_notice(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    started_idle(manager, context)
    current = meta(session_paths)
    current["notice"] = {"sentences": ["The session moved."], "facts": []}
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(current))
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert meta(session_paths)["notice"]["sentences"] == ["The session moved.", SENTENCE]


def test_reload_only_for_an_idle_session_with_a_conversation(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    assert not manager.reload(SESSION, (CONFIG,), SENTENCE)  # unknown
    manager.create(request())
    manager.start(SESSION)
    assert not manager.reload(SESSION, (CONFIG,), SENTENCE)  # starting, not idle
    set_session(context, state="idle")
    assert not manager.reload(SESSION, (CONFIG,), SENTENCE)  # no conversation yet
    set_session(context, claude_session_id=RESUME)
    manager._stopping.add(SESSION)
    assert not manager.reload(SESSION, (CONFIG,), SENTENCE)
    manager._stopping.discard(SESSION)
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)


def test_reload_stops_when_the_session_turned_meanwhile(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started_idle(manager, context)
    monkeypatch.setattr(fake_system, "stop_unit", lambda name: set_session(context, state="working"))
    assert not manager.reload(SESSION, (CONFIG,), SENTENCE)


@pytest.mark.parametrize("starting", [True, False])
def test_the_start_up_hook_leaves_an_agent_alone_that_is_being_replaced(
    manager: sessions.SessionManager,
    context: ControlContext,
    tmux_runner: TmuxRunner,
    monkeypatch: pytest.MonkeyPatch,
    starting: bool,
) -> None:
    """The control process serves requests before its start-up hook: watching the session again while its agent is
    replaced would find the closed pane and end it ``agent_exited``. `test_codex_session_kinds` has the same for the
    second program."""
    started_idle(manager, context)
    if starting:
        set_session(context, state="agent_starting")
    replaced, found = manager._running[SESSION], list[dict[str, str]]()
    monkeypatch.setattr(manager.system, "stop_unit", lambda name: found.append(manager.reattach()))
    assert manager.restart(SESSION) if starting else manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert found == [{}]
    assert manager._running[SESSION] is not replaced
    assert manager._running[SESSION].start is not None  # the new run, not one attached again
    assert tmux_runner.subcommands().count("new-session") == 2
    assert manager._rerunning == set()


def failures(context: ControlContext) -> list[str]:
    found, _ = context.journal.read(after=0, limit=1000)
    bodies = [record["body"] for record in found if record["kind"] == "session.state"]
    return [body["reason"] for body in bodies if body["state"] == "failed"]


@pytest.mark.parametrize("end", ["error", "turned", "stopped", "closing"])
def test_a_replacement_that_ends_without_a_next_run_leaves_no_running_session(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    """The agent is gone and nobody watches the session: it ends ``agent_exited``. One that was stopped meanwhile keeps
    its end, and at the end of the control process the next one finds the session."""
    started_idle(manager, context)
    stop_unit = fake_system.stop_unit

    def meanwhile(name: str) -> None:
        monkeypatch.setattr(fake_system, "stop_unit", stop_unit)
        if end == "turned":
            set_session(context, state="working")
        elif end == "stopped":
            manager.stop(SESSION)
        else:
            if end == "closing":
                manager._closed.set()
            raise OSError("no process")

    monkeypatch.setattr(fake_system, "stop_unit", meanwhile)
    if end in ("error", "closing"):
        with pytest.raises(OSError, match="no process"):
            manager.reload(SESSION, (CONFIG,), SENTENCE)
    else:
        assert not manager.reload(SESSION, (CONFIG,), SENTENCE)
    manager._closed.clear()  # the fixture closes the manager itself
    session = context.state.session(SESSION)
    assert session is not None
    assert session.state == {"stopped": "stopped", "closing": "idle"}.get(end, "failed")
    assert failures(context) == (["agent_exited"] if end in ("error", "turned") else [])
    assert (manager._rerunning, manager._running) == (set(), {})


def test_the_mark_of_a_replacement_goes_with_the_launch_of_the_next_run(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In one step: a next run that ends at once is its own watcher's, and nothing else ends the session for it."""
    started_idle(manager, context)
    unreplaced: list[str] = []
    monkeypatch.setattr(manager, "_not_replaced", unreplaced.append)
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert (manager._rerunning, unreplaced) == (set(), [])
    assert SESSION in manager._running


def test_a_replacement_that_cannot_be_prepared_leaves_the_agent_as_it_was(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_idle(manager, context)
    running = manager._running[SESSION]

    def broken() -> str:
        raise OSError("no random")

    monkeypatch.setattr(sessions, "new_token", broken)
    with pytest.raises(OSError, match="no random"):
        manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert manager._running == {SESSION: running}
    assert (running.stopped, manager._rerunning) == (False, set())


def record_orchestrator(context: ControlContext, session_id: str, phase: str = "claimed") -> None:
    """This VM's orchestrator record (``guest_meta``), as the claim or an import writes it."""
    record = orchestrator.Record(session_id, phase, {"pairing_id": PAIRING_ID})
    with context.journal.transaction() as db:
        db.execute(
            "INSERT OR REPLACE INTO guest_meta (key, value) VALUES (?, ?)",
            (orchestrator.META_KEY, canonical(record.to_json())),
        )


def test_a_suspend_and_resume_in_the_same_vm_keeps_the_orchestrator_server(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    """A billing, model or golden pause suspends the agent's unit and keeps the claim; the runner's resume starts the
    agent anew with ``--resume``. That launch carries the second server, so the resumed orchestrator keeps its tools
    (before: only the reload after the claim passed it, and nothing reloaded after a resume in the same VM)."""
    started_idle(manager, context)
    record_orchestrator(context, SESSION)
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert launched_argv(session_paths).count(CONFIG) == 1  # the reload's own configuration, not a second copy
    manager.stop(SESSION, "suspended")
    manager.create(request())  # the runner's resume: POST /v1/sessions with the same session ID
    assert manager.start(SESSION)
    argv = launched_argv(session_paths)
    assert argv.count(CONFIG) == 1
    index = argv.index("--mcp-config")
    assert argv[index + 1 : index + 3] == ["/opt/agent-guest/mcp.json", CONFIG]
    assert argv[argv.index("--resume") + 1] == RESUME


@pytest.mark.parametrize("claim", [None, ("claimed", OTHER), ("keys", SESSION)])
def test_a_resume_without_the_claim_of_this_session_has_no_orchestrator_server(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_paths: sessions.Paths,
    claim: tuple[str, str] | None,
) -> None:
    started_idle(manager, context)
    if claim is not None:
        record_orchestrator(context, claim[1], claim[0])
    manager.stop(SESSION, "suspended")
    manager.create(request())
    assert manager.start(SESSION)
    assert CONFIG not in launched_argv(session_paths)


def test_the_reloaded_command_line_carries_both_configurations(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    started_idle(manager, context)
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)
    argv = launched_argv(session_paths)
    index = argv.index("--mcp-config")
    assert argv[index + 1 : index + 3] == ["/opt/agent-guest/mcp.json", CONFIG]
    assert argv[argv.index("--resume") + 1] == RESUME
