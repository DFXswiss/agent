"""U-GST-final-archive (ADR-5806 step 4, guest change SUBAGENT-FINAL-ARCHIVE): a subagent whose start orders its final
archive stays on the guest after its end, also after its export, until the runner released it, and leaves with the next
cleanup run then (``sessions.archive_ordered``, ``SessionManager.release``, ``let_go``, ``released_at``,
``cleanup``; ``control_routes/release.py``).

Before the change a subagent was released at its end, because no runner took an export of it. A runner before the
change names no ``final_archive``, and its subagents leave as before (``test_disk_cleanup.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.state import Session, StateError
from tests.platform.guest.conftest import ControlClient, FakeClock
from tests.platform.guest.sessions.conftest import TASK, FakeSystem, request
from tests.platform.guest.sessions.test_disk_cleanup import GIB, Disk, exists

MAIN = "01a1ee56-5e00-7003-8f1b-340691d99fd1"
CHILD = "01a1ee56-5e00-7003-8f1b-340691d99fd2"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99fd3"
UNKNOWN = "01a1ee56-5e00-7003-8f1b-340691d99fd4"


def child(manager: sessions.SessionManager, session_id: str = CHILD, *, ordered: bool = True) -> None:
    """A subagent that ran and was stopped now, its final archive ordered at its start unless ``ordered`` is False."""
    changes: dict[str, Any] = {"session_id": session_id, "depth": 1, "parent_session_id": MAIN}
    if ordered:
        changes[sessions.ARCHIVE_FIELD] = True
    manager.create(request(**changes))
    manager.stop(session_id)


def control(client: ControlClient, session_id: str) -> tuple[int, object]:
    reply = client.request("POST", f"/v1/sessions/{session_id}/control", {"action": "release"})
    return reply.status, reply.json()


def test_the_order_is_read_from_the_start_and_kept_in_the_meta_file(manager: sessions.SessionManager) -> None:
    assert sessions.archive_ordered({sessions.ARCHIVE_FIELD: True})
    assert not sessions.archive_ordered({})
    assert not sessions.archive_ordered({sessions.ARCHIVE_FIELD: False})
    child(manager)
    child(manager, OTHER, ordered=False)
    assert manager._meta(CHILD)[sessions.ARCHIVE_FIELD] is True
    assert manager._meta(OTHER)[sessions.ARCHIVE_FIELD] is False


def test_a_main_session_with_the_order_is_refused(manager: sessions.SessionManager) -> None:
    with pytest.raises(sessions.SessionError) as refused:
        manager.create(request(session_id=MAIN, **{sessions.ARCHIVE_FIELD: True}))
    assert refused.value.code == "request_invalid"
    assert not exists(manager, MAIN)


@pytest.mark.parametrize("free", [15 * GIB, 1 * GIB])
def test_an_export_alone_never_lets_an_ordered_subagent_go(
    manager: sessions.SessionManager, clock: FakeClock, free: int
) -> None:
    """A device that stops after it received the export and before it sealed it has no copy: only its release says it
    has one, so the guest keeps the subagent, also while its disk is short."""
    manager.disk = Disk(manager.paths.sessions_root, free)
    child(manager)
    manager.saved(CHILD, clock.now())  # the runner's export was handed out to its last byte
    assert manager.released_at(CHILD, manager._meta(CHILD), 0.0) is None
    clock.advance(sessions.RETENTION_SECONDS - 1)
    assert manager.cleanup() == []
    assert exists(manager, CHILD)
    manager.release(CHILD)
    assert manager.cleanup() == [CHILD]


def test_an_ordered_subagent_without_export_and_release_leaves_after_the_retention(
    manager: sessions.SessionManager, clock: FakeClock, capsys: pytest.CaptureFixture[str]
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB)
    child(manager)
    clock.advance(sessions.RETENTION_SECONDS - 1)
    assert manager.cleanup() == []  # not saved on the host: it stays also while the disk is short
    assert "disk short after cleanup: removed=0 not_saved=1" in capsys.readouterr().err
    clock.advance(1)
    assert manager.cleanup() == [CHILD]


def test_a_released_subagent_leaves_with_the_next_cleanup_run(
    manager: sessions.SessionManager, clock: FakeClock
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    child(manager)
    child(manager, OTHER)
    clock.advance(5)
    manager.saved(CHILD, clock.now())
    manager.release(CHILD)
    assert manager._meta(CHILD)["released_at"] == clock.now()
    assert manager.let_go(CHILD, manager._meta(CHILD))
    assert not manager.let_go(OTHER, manager._meta(OTHER))
    assert manager.cleanup() == [CHILD]  # no grace time: the host holds the archive
    assert not exists(manager, CHILD)
    assert exists(manager, OTHER)
    assert CHILD not in manager._released


def test_a_release_without_an_export_lets_the_subagent_go_as_well(
    manager: sessions.SessionManager, clock: FakeClock
) -> None:
    """The runner takes no archive and recorded why (a hub that takes none, a request that ran out of attempts)."""
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    child(manager)
    manager.release(CHILD)
    assert manager.released_at(CHILD, manager._meta(CHILD), 0.0) == clock.now()
    assert manager.cleanup() == [CHILD]


def test_a_second_release_changes_nothing(manager: sessions.SessionManager, clock: FakeClock) -> None:
    child(manager)
    manager.release(CHILD)
    first = manager._meta(CHILD)["released_at"]
    clock.advance(30)
    manager.release(CHILD)
    assert manager._meta(CHILD)["released_at"] == first
    assert manager._released == {CHILD: first}


def test_a_release_the_full_disk_refuses_stays_in_memory(
    manager: sessions.SessionManager,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB, per_session=10 * GIB)
    child(manager)

    def full(session_id: str, value: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(manager, "_write_meta", full)
    manager.release(CHILD)
    monkeypatch.undo()
    assert "release of a session not recorded" in capsys.readouterr().err
    assert "released_at" not in manager._meta(CHILD)
    assert manager.let_go(CHILD, manager._meta(CHILD))
    assert manager.cleanup() == [CHILD]


def test_a_user_that_cannot_be_removed_keeps_the_released_subagent_for_the_next_run(
    manager: sessions.SessionManager, fake_system: FakeSystem
) -> None:
    child(manager)
    manager.release(CHILD)
    fake_system.fail_remove = True
    assert manager.cleanup() == []
    assert CHILD in manager._released
    fake_system.fail_remove = False
    assert manager.cleanup() == [CHILD]


def test_only_an_ended_subagent_is_released(manager: sessions.SessionManager, context: ControlContext) -> None:
    with pytest.raises(StateError) as unknown:
        manager.release(UNKNOWN)
    assert unknown.value.code == "not_found"
    manager.create(request(session_id=OTHER, depth=1, parent_session_id=MAIN, **{sessions.ARCHIVE_FIELD: True}))
    with pytest.raises(StateError) as live:
        manager.release(OTHER)  # it has not ended: the end is the hub's or the parent's order, never the release
    assert live.value.code == "state_conflict"
    manager.create(request(session_id=MAIN))
    manager.stop(MAIN)
    with pytest.raises(StateError) as main:
        manager.release(MAIN)  # a main session leaves by its export alone
    assert main.value.code == "state_conflict"
    assert manager._released == {}
    assert "released_at" not in manager._meta(MAIN)


def test_a_subagent_removed_before_answers_the_release_again(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """Its row stays in the journal after the cleanup removed it: the runner's second try finds nothing left to free."""
    context.state.save_session(Session(CHILD, -1, "0" * 64, "stopped", "/w", None, "2026-11-21T10:00:00.000Z"))
    manager.release(CHILD)
    assert manager._released == {}
    assert not Path(manager._meta_file(CHILD)).exists()


def test_a_subagent_without_the_order_leaves_as_before_and_may_be_released(
    manager: sessions.SessionManager, clock: FakeClock
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    child(manager, ordered=False)
    child(manager, OTHER, ordered=False)
    assert manager.released_at(CHILD, manager._meta(CHILD), 7.0) == 7.0  # released at its end, as before the change
    manager.release(OTHER)
    assert manager.cleanup() == [OTHER]
    clock.advance(sessions.SAVED_GRACE_SECONDS)
    assert manager.cleanup() == [CHILD]


def test_the_control_action_releases_an_ended_subagent(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    assert sessions.control_actions()["release"].__module__ == "agent_guest.control_routes.release"
    assert control(control_client, UNKNOWN) == (404, {"error": "not_found"})
    manager.create(request(session_id=CHILD, depth=1, parent_session_id=MAIN, **{sessions.ARCHIVE_FIELD: True}))
    assert control(control_client, CHILD) == (409, {"error": "state_conflict"})
    manager.stop(CHILD)
    assert control(control_client, CHILD) == (200, {})
    assert control(control_client, CHILD) == (200, {})
    assert manager.cleanup() == [CHILD]
    assert control(control_client, CHILD) == (200, {})  # removed: its row stays in the journal


def test_a_release_names_no_task(control_client: ControlClient, manager: sessions.SessionManager) -> None:
    child(manager)
    body = {"action": "release", "task_id": TASK}
    reply = control_client.request("POST", f"/v1/sessions/{CHILD}/control", body)
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid"})
    assert not manager.let_go(CHILD, manager._meta(CHILD))
