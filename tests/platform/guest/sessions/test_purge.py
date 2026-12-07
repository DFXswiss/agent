"""U-GST-purge (ADR-724): the control action ``purge`` removes what is left of an ended session at once - directories,
harness file, meta file, user - whether or not the host holds its final state, and only of an ended session
(``sessions.SessionManager.purge``, ``control_routes/purge.py``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import purge as purge_route
from agent_guest.state import StateError
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import FakeSystem, request

FIRST = "01a1ee56-5e00-7003-8f1b-340691d99fc1"
LIVE = "01a1ee56-5e00-7003-8f1b-340691d99fc2"
UNKNOWN = "01a1ee56-5e00-7003-8f1b-340691d99fc3"


def control(client: ControlClient, session_id: str) -> tuple[int, object]:
    reply = client.request("POST", f"/v1/sessions/{session_id}/control", {"action": "purge"})
    return reply.status, reply.json()


def test_purge_removes_an_ended_session_at_once(
    manager: sessions.SessionManager, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)  # ended, its final state not saved on the host: the ADR-539 cleanup would keep it
    directory = Path(manager.paths.session_dir(FIRST))
    (directory / "work").mkdir(parents=True, exist_ok=True)
    (directory / "work" / "checkout.txt").write_text("content of the task", encoding="utf-8")
    assert manager.cleanup() == []
    assert control(control_client, FIRST) == (200, {})
    assert not directory.exists()
    assert not Path(manager.paths.harness_file(FIRST)).exists()
    assert not Path(manager._meta_file(FIRST)).exists()
    assert control(control_client, FIRST) == (200, {})  # a repeat finds nothing left and answers the same


def test_purge_refuses_a_session_that_has_not_ended(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    manager.create(request(session_id=LIVE))
    assert control(control_client, LIVE) == (409, {"error": "state_conflict"})
    assert Path(manager.paths.session_dir(LIVE)).exists()
    assert control(control_client, UNKNOWN) == (404, {"error": "not_found"})


def test_a_user_that_cannot_be_removed_answers_unavailable(
    manager: sessions.SessionManager, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    fake_system.fail_remove = True
    assert control(control_client, FIRST) == (503, {"error": "unavailable"})
    fake_system.fail_remove = False
    assert control(control_client, FIRST) == (200, {})


def test_purge_of_an_unknown_session_raises_not_found(manager: sessions.SessionManager, context: ControlContext) -> None:
    with pytest.raises(StateError) as raised:
        manager.purge(UNKNOWN)
    assert raised.value.code == "not_found"


def test_the_module_registers_the_action() -> None:
    assert purge_route.CONTROL_ACTIONS == {"purge": purge_route.purge}
    assert sessions.control_actions()["purge"] is purge_route.purge
