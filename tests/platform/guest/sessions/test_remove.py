"""U-GST-sessions remove (ADR-541): the control action ``remove`` takes away the sandbox of a session that does not run
here - ``stopped``, ``failed``, or ``suspended`` because it continues on another VM - now instead of after the
retention. The runner decides which (``agent_runner.vm.workspaces``); the guest refuses every session whose agent may
run."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import control
from agent_guest.sandbox import unit
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, request

USER = unit.user_name(SESSION)


def suspended(manager: sessions.SessionManager, context: ControlContext) -> None:
    """A created session as a suspended one (it rested here, then moved to another VM)."""
    manager.create(request())
    manager._starts.pop(SESSION)
    found = context.state.session(SESSION)
    assert found is not None
    context.state.save_session(dataclasses.replace(found, state="suspended"))


def gone(paths: sessions.Paths) -> bool:
    return not any(
        Path(path).exists()
        for path in (
            paths.session_dir(SESSION),
            paths.harness_file(SESSION),
            f"{paths.meta_dir}/{SESSION}.json",
        )
    )


def trash(paths: sessions.Paths) -> list[str]:
    try:
        return os.listdir(f"{paths.sessions_root}/{sessions.TRASH_DIR}")
    except FileNotFoundError:
        return []


def test_a_stopped_sandbox_is_removed_now_and_its_id_stays_ended(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    session_paths: sessions.Paths,
) -> None:
    manager.create(request())
    Path(session_paths.session_dir(SESSION), "work", "big").write_bytes(b"x" * 4096)
    manager.stop(SESSION)
    control.CONTROL_ACTIONS["remove"](context, SESSION)
    assert gone(session_paths)
    assert trash(session_paths) == []
    assert fake_system.removed == [USER]
    found = context.state.session(SESSION)
    assert found is not None and found.state == "stopped"  # the row stays: a new request is still state_conflict
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(request())
    assert raised.value.code == "state_conflict"
    manager.remove(SESSION)  # again: nothing left, no error
    assert manager.cleanup() == []


def test_a_suspended_sandbox_of_a_moved_session_is_removed_and_the_session_forgotten(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    session_paths: sessions.Paths,
) -> None:
    """The session continues on another VM; when it comes back here later it is created anew (a restore)."""
    suspended(manager, context)
    manager.remove(SESSION)
    assert gone(session_paths)
    assert context.state.session(SESSION) is None
    with context.journal.transaction() as db:
        assert db.execute("SELECT count(*) FROM session WHERE id = ?", (SESSION,)).fetchone() == (0,)
    manager.create(request())  # a new sandbox of the same ID
    found = context.state.session(SESSION)
    assert found is not None and found.state == "sandbox_ready"
    with pytest.raises(sessions.SessionError) as raised:
        manager.remove("01a1ee56-5e01-7008-8f1b-340691d99f0a")
    assert raised.value.code == "not_found"


def test_a_session_whose_agent_may_run_keeps_its_sandbox(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    manager.create(request())  # sandbox_ready, its start pending
    with pytest.raises(sessions.SessionError) as raised:
        manager.remove(SESSION)
    assert raised.value.code == "state_conflict"
    manager.stop(SESSION)
    manager._stopping.add(SESSION)  # a stop that has not finished yet
    with pytest.raises(sessions.SessionError) as raised:
        manager.remove(SESSION)
    assert raised.value.code == "state_conflict"
    assert Path(session_paths.session_dir(SESSION)).is_dir()


def test_a_user_that_cannot_be_removed_is_unavailable_and_the_trash_is_emptied_later(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    session_paths: sessions.Paths,
) -> None:
    suspended(manager, context)
    fake_system.fail_remove = True
    with pytest.raises(sessions.SessionError) as raised:
        manager.remove(SESSION)
    assert raised.value.code == "unavailable"
    assert not Path(session_paths.session_dir(SESSION)).exists()
    assert len(trash(session_paths)) == 1  # moved, not yet deleted
    assert context.state.session(SESSION) is not None  # kept: the next remove tries the user again
    manager.cleanup()
    assert trash(session_paths) == []
    fake_system.fail_remove = False
    manager.remove(SESSION)
    assert context.state.session(SESSION) is None
