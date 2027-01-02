"""Shortening a conversation of the second program (ADR-064 section 1b): when its request for a summary may leave
outside a confirmed turn (``sessions.SessionManager.shortening``, op ``turn.check``), what closes that again and what
never opens it, and the one pair of records each shortening leaves, also one the program makes inside a turn.

Real workers over the scripted program of ``test_codex_terminal.py``; no executable, no provider."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_guest import sessions
from agent_guest.codex_stdio import COMPACTION_ITEM, COMPACTION_SECONDS, CodexStdioSession
from agent_guest.codex_terminal import Typed
from agent_guest.control import ControlContext
from agent_guest.control_routes import control as control_routes
from agent_guest.control_routes import turns
from agent_guest.state import StateError
from tests.platform.guest.sessions.conftest import SESSION
from tests.platform.guest.sessions.test_codex_lifecycle import records, state_of, wait_for
from tests.platform.guest.sessions.test_codex_terminal import (
    THREAD,
    Running,
    window,  # noqa: F401 - the fixture of every test of this module
)

CLOSED = {"confirmed": False, "compaction": False}
OPEN = {"confirmed": False, "compaction": True}
TURN = "compact-1"


def gate(running: Running) -> dict[str, Any]:
    return turns.check(running.context, {"session_id": SESSION})


def compactions(context: ControlContext) -> list[str]:
    return [body["event"] for body in records(context, "session.hook") if body["event"].endswith("Compact")]


def started(turn: str = TURN) -> dict[str, Any]:
    return {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": turn}}}


def ended(status: str, turn: str = TURN) -> dict[str, Any]:
    return {"method": "turn/completed", "params": {"threadId": THREAD, "turn": {"id": turn, "status": status}}}


def item(event: str, item_id: str, turn: str = TURN, kind: str = COMPACTION_ITEM) -> dict[str, Any]:
    found = {"id": item_id, "type": kind}
    return {"method": f"item/{event}", "params": {"threadId": THREAD, "turnId": turn, "item": found}}


def protocol_of(running: Running) -> CodexStdioSession:
    found = running.manager._codex[SESSION].protocol
    assert isinstance(found, CodexStdioSession)
    return found


def typed(running: Running, kind: str = "compact") -> list[dict[str, Any] | None]:
    """A person types ``/compact`` in the session's terminal."""
    terminal = running.manager._codex[SESSION].terminal
    assert terminal is not None
    given: list[dict[str, Any] | None] = []
    assert terminal.submit(Typed(kind, "", given.append))
    return given


def shortening(running: Running) -> CodexStdioSession:
    """A typed shortening the program works on."""
    running.program.compacts = [{"result": {}}, started()]
    protocol = protocol_of(running)
    assert gate(running) == CLOSED
    typed(running)
    wait_for(lambda: protocol._active is not None and protocol._active.turn_id == TURN)
    assert gate(running) == OPEN
    return protocol


def turn_of(running: Running, *messages: dict[str, Any]) -> None:
    """The program answers the next turn, ``own-1``, with ``messages`` after its start."""
    program = running.program
    write = program.write

    def scripted(data: bytes) -> None:
        value = json.loads(data)
        if value.get("method") != "turn/start":
            write(data)
            return
        program.write = write  # type: ignore[method-assign]
        program.requests.append(value)
        program.say({"id": value["id"], "result": {"turn": {"id": "own-1"}}}, *messages)

    program.write = scripted  # type: ignore[method-assign]
    screen = running.screen()
    answer = screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "Work."}]})
    assert "result" in answer
    screen.close()


def typed_interrupt(running: Running) -> None:
    screen = running.screen()
    assert "result" in screen.ask("turn/interrupt", {"threadId": THREAD, "turnId": TURN})
    screen.close()


AT_ONCE: dict[str, Callable[[Running], object]] = {
    "interrupt": lambda running: control_routes.interrupt(running.context, SESSION),
    "interrupt in the terminal": typed_interrupt,
    "suspend": lambda running: control_routes.suspend(running.context, SESSION),
    "stop": lambda running: running.manager.stop(SESSION),
    "failed session": lambda running: running.manager.fail_running(SESSION, "hook_unavailable"),
    "reload": lambda running: running.manager.reload(SESSION, (), "The configuration changed."),
    "new control process": lambda running: sessions.install(
        running.context,
        sessions.SessionManager(
            context=running.context,
            system=running.manager.system,
            tmux=running.manager.tmux,
            driver=running.manager.driver,
            paths=running.manager.paths,
        ),
    ),
}


@pytest.mark.parametrize("how", AT_ONCE)
def test_what_ends_a_shortening_closes_the_window_at_once(window: Running, how: str) -> None:  # noqa: F811
    shortening(window)
    AT_ONCE[how](window)
    assert gate(window) == CLOSED
    assert compactions(window.context) == ["PreCompact"]


@pytest.mark.parametrize(
    ("said", "events"),
    [
        (ended("completed"), ["PreCompact", "PostCompact"]),
        (ended("failed"), ["PreCompact"]),
        (ended("interrupted"), ["PreCompact"]),
        ({"method": "response.failed", "params": {"threadId": THREAD, "turnId": TURN}}, ["PreCompact"]),
        (None, ["PreCompact"]),
    ],
    ids=["finished", "failed", "interrupted", "broken", "the program is gone"],
)
def test_the_window_ends_with_the_shortening(
    window: Running,  # noqa: F811
    said: dict[str, Any] | None,
    events: list[str],
) -> None:
    shortening(window)
    if said is None:
        window.program.close()
    else:
        window.program.say(said)
    wait_for(lambda: gate(window) == CLOSED)
    wait_for(lambda: compactions(window.context) == events)


def test_the_window_ends_after_a_bound_of_time(window: Running) -> None:  # noqa: F811
    protocol = shortening(window)
    now = time.monotonic()
    protocol.clock = lambda: now + COMPACTION_SECONDS + 1
    assert protocol._active is not None  # the program still works on it
    assert gate(window) == CLOSED


def test_an_interrupt_before_the_program_named_the_turn_closes_the_window_for_good(
    window: Running,  # noqa: F811
) -> None:
    window.program.compacts = [{"result": {}}]
    given = typed(window)
    wait_for(lambda: given == [{}])
    assert gate(window) == OPEN
    with pytest.raises(sessions.SessionError, match="state_conflict"):
        control_routes.interrupt(window.context, SESSION)
    assert gate(window) == CLOSED
    window.program.say(started())
    protocol = protocol_of(window)
    wait_for(lambda: protocol._active is not None and protocol._active.turn_id == TURN)
    assert gate(window) == CLOSED


def test_the_window_is_the_sessions_own(window: Running) -> None:  # noqa: F811
    shortening(window)
    assert not window.manager.shortening("01a1ee56-5e00-7000-8000-00000000ffff")


def test_a_shortening_the_program_refuses_leaves_no_window(window: Running) -> None:  # noqa: F811
    window.program.compacts = [{"error": {"code": -1, "message": "nothing to compact"}}]
    given = typed(window)
    wait_for(lambda: given == [None])
    assert gate(window) == CLOSED


def test_nothing_the_program_sends_opens_the_window(window: Running) -> None:  # noqa: F811
    """Neither its notifications nor a hook with the session's token, which reaches the op ``turn.compaction``."""
    window.program.say(started(), item("started", "item-1"))
    with pytest.raises(StateError, match="state_conflict"):
        turns.compaction(window.context, {"session_id": SESSION, "open": True})
    assert gate(window) == CLOSED
    # also with a record that names no program
    window.manager._write_meta(SESSION, {})
    with pytest.raises(StateError, match="state_conflict"):
        turns.compaction(window.context, {"session_id": SESSION, "open": True})
    assert gate(window) == CLOSED


def test_a_shortening_inside_a_turn_opens_no_window_and_leaves_one_pair(
    window: Running,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two in one turn, each told twice, next to another item and one of another turn."""
    compacted: list[str] = []
    monkeypatch.setattr(window.manager, "compacted", compacted.append)
    turn_of(
        window,
        item("started", "one", "own-1"),
        item("started", "one", "own-1"),
        item("started", "file", "own-1", "fileChange"),
        item("completed", "file", "own-1", "fileChange"),
        item("completed", "one", "other-turn"),
        item("completed", "one", "own-1"),
        item("completed", "one", "own-1"),
        item("started", "two", "own-1"),
        item("completed", "two", "own-1"),
        item("started", "three", "own-1"),
    )
    wait_for(lambda: compactions(window.context) == ["PreCompact", "PostCompact"] * 2 + ["PreCompact"])
    assert state_of(window.context) == "working"
    assert gate(window) == {"confirmed": True, "compaction": False}
    window.program.say(ended("failed", "own-1"))
    wait_for(lambda: state_of(window.context) == "idle")
    assert gate(window) == CLOSED
    # the third one never ended: the hub must not take the conversation for one that fits again
    assert compactions(window.context)[-1] == "PreCompact"
    assert compacted == [SESSION, SESSION]


def test_a_typed_shortening_the_program_announces_as_well_leaves_one_pair(window: Running) -> None:  # noqa: F811
    window.program.compacts = [
        {"result": {}},
        started(),
        item("started", "one"),
        item("completed", "one"),
        ended("completed"),
    ]
    typed(window)
    wait_for(lambda: compactions(window.context) == ["PreCompact", "PostCompact"])
    turn_of(window, ended("completed", "own-1"))
    wait_for(lambda: state_of(window.context) == "idle")
    assert compactions(window.context) == ["PreCompact", "PostCompact"]


def test_a_journal_that_takes_no_note_ends_neither_the_shortening_nor_the_turn(
    window: Running,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def busy(*_record: object) -> int:
        raise sqlite3.OperationalError("database is locked")

    append = window.context.journal.append
    monkeypatch.setattr(window.context.journal, "append", busy)
    window.program.compacts = [{"result": {}}, started(), ended("completed")]
    typed(window)
    turn_of(window, item("started", "one", "own-1"), item("completed", "one", "own-1"), ended("completed", "own-1"))
    wait_for(lambda: state_of(window.context) == "idle")
    monkeypatch.setattr(window.context.journal, "append", append)
    assert compactions(window.context) == []


def test_rules_that_cannot_be_noted_end_neither_the_shortening_nor_the_turn(
    window: Running,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def full(_session_id: str) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(window.manager, "compacted", full)
    window.program.compacts = [{"result": {}}, started(), ended("completed")]
    typed(window)
    turn_of(window, item("started", "one", "own-1"), item("completed", "one", "own-1"), ended("completed", "own-1"))
    wait_for(lambda: state_of(window.context) == "idle")
    assert compactions(window.context) == ["PreCompact", "PostCompact"] * 2
    told = f"agent-guest-control: session {SESSION} keeps its old rules after a shortening\n"
    assert capsys.readouterr().err.count(told) == 2
