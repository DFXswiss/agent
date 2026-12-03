"""U-GST-disk: ended sessions leave the guest once the host holds their final state, by disk pressure first (ADR-539;
``sessions.SessionManager.saved``, ``released_at``, ``short_of_disk``, ``cleanup``; ``control_routes/context.py``).

The incident of 2026-12-03: a VM's root file system was full with the workspaces of 117 sessions that had ended within
the seven days of the former retention, and every new session on it failed ``sandbox_failed``. The rules: a session
leaves an hour after the host got its final state (an export that began after its end, handed out to its last byte;
a subagent at its end, it has no checkpoint), and while the disk is short already ``PRESSURE_SETTLE_SECONDS`` after
it, oldest end first and only until the disk is not short any more; never a session that is live, suspended or not
saved on the host; seven days after its end in any case.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import context as context_route
from agent_guest.state import Session
from tests.platform.guest.conftest import ControlClient, FakeClock
from tests.platform.guest.sessions.conftest import TASK, FakeSystem, request
from tests.platform.guest.sessions.test_contexts import LIMITS, build_session

GIB = 1 << 30
FIRST = "01a1ee56-5e00-7003-8f1b-340691d99fb1"
SECOND = "01a1ee56-5e00-7003-8f1b-340691d99fb2"
THIRD = "01a1ee56-5e00-7003-8f1b-340691d99fb3"
UNSAVED = "01a1ee56-5e00-7003-8f1b-340691d99fb4"
CHILD = "01a1ee56-5e00-7003-8f1b-340691d99fb5"
LIVE = "01a1ee56-5e00-7003-8f1b-340691d99fb6"
PAUSED = "01a1ee56-5e00-7003-8f1b-340691d99fb7"
FOREVER = "01a1ee56-5e00-7003-8f1b-340691d99fb8"


class Disk:
    """A file system of 20 GiB (short below 6 GiB free) whose free space grows by `per_session` with every session
    directory removed."""

    def __init__(self, root: str, free: int, per_session: int = 0) -> None:
        self.root, self.free, self.per_session = root, free, per_session
        self.dirs: int | None = None
        self.calls: list[str] = []

    def __call__(self, path: str) -> tuple[int, int]:
        self.calls.append(path)
        present = sum(1 for entry in Path(self.root).iterdir() if entry.is_dir()) if Path(self.root).exists() else 0
        if self.dirs is None:
            self.dirs = present
        return self.free + (self.dirs - present) * self.per_session, 20 * GIB


def ended(manager: sessions.SessionManager, session_id: str, *, depth: int = 0) -> None:
    """A session that ran and was stopped now (its end time is the clock's now)."""
    changes: dict[str, Any] = {"session_id": session_id}
    if depth:
        changes |= {"depth": depth, "parent_session_id": FIRST}
    manager.create(request(**changes))
    manager.stop(session_id)


def exists(manager: sessions.SessionManager, session_id: str) -> bool:
    return Path(manager.paths.session_dir(session_id)).exists()


def test_a_saved_session_leaves_an_hour_after_the_host_got_its_final_state(
    manager: sessions.SessionManager, clock: FakeClock
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    ended(manager, FIRST)
    clock.advance(10)
    manager.saved(FIRST, clock.now())
    assert manager._meta(FIRST)["saved_at"] == clock.now()
    clock.advance(sessions.SAVED_GRACE_SECONDS - 1)
    assert manager.cleanup() == []
    clock.advance(1)
    assert manager.cleanup() == [FIRST]
    assert not exists(manager, FIRST)
    assert FIRST not in manager._saved


def test_a_main_session_without_its_final_export_stays_also_when_the_disk_is_short(
    manager: sessions.SessionManager, clock: FakeClock, capsys: pytest.CaptureFixture[str]
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB)
    ended(manager, UNSAVED)
    clock.advance(sessions.RETENTION_SECONDS - 1)
    assert manager.cleanup() == []
    assert exists(manager, UNSAVED)
    assert "disk short after cleanup: removed=0 not_saved=1" in capsys.readouterr().err
    clock.advance(1)
    assert manager.cleanup() == [UNSAVED]  # the backstop of seven days


def test_an_export_that_began_before_the_end_does_not_count(manager: sessions.SessionManager, clock: FakeClock) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    manager.create(request(session_id=FIRST))
    began = clock.now()
    manager.saved(FIRST, began)  # still running: nothing is recorded
    clock.advance(5)
    manager.stop(FIRST)
    manager.saved(FIRST, began)  # began before the end: not its final state
    assert "saved_at" not in manager._meta(FIRST)
    clock.advance(sessions.SAVED_GRACE_SECONDS)
    assert manager.cleanup() == []


def test_saved_ignores_unknown_sessions_and_ones_without_an_end_time(
    manager: sessions.SessionManager, context: ControlContext, clock: FakeClock
) -> None:
    manager.saved(FIRST, clock.now())
    context.state.save_session(Session(SECOND, -1, "0" * 64, "failed", "/w", None, "2026-11-21T10:00:00.000Z"))
    manager.saved(SECOND, clock.now())
    assert manager._saved == {}
    assert manager._meta(SECOND) == {}


def test_a_meta_file_the_full_disk_refuses_keeps_the_saved_state_in_memory(
    manager: sessions.SessionManager,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB, per_session=10 * GIB)
    ended(manager, FIRST)

    def full(session_id: str, value: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(manager, "_write_meta", full)
    manager.saved(FIRST, clock.now())
    assert "saved state of a session not recorded" in capsys.readouterr().err
    monkeypatch.undo()
    assert "saved_at" not in manager._meta(FIRST)
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS)
    assert manager.cleanup() == [FIRST]


def test_an_end_the_full_disk_refused_stays_in_memory(
    manager: sessions.SessionManager,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Review 1 of ADR-539: a session that ends while the disk is full must still be found by the cleanup - its end is
    kept in memory when the meta file cannot take it, and the stop itself does not fail."""
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB, per_session=10 * GIB)
    manager.create(request(session_id=FIRST))

    def full(session_id: str, value: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(manager, "_write_meta", full)
    manager.stop(FIRST)
    monkeypatch.undo()
    assert "end of a session not recorded" in capsys.readouterr().err
    assert manager._meta(FIRST)["stopped_at"] is None  # the meta file of the start
    assert manager.end_time(FIRST, manager._meta(FIRST)) == clock.now()
    manager.saved(FIRST, clock.now())
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS)
    assert manager.cleanup() == [FIRST]
    assert FIRST not in manager._stopped


def test_an_ended_session_without_a_known_end_counts_from_the_first_cleanup(
    manager: sessions.SessionManager, context: ControlContext, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ended session whose end was never recorded (no meta file, or a restart lost the memory) ends for the
    cleanup when it first sees it; the end is written when the disk takes it, so the seven days still end it."""
    for session_id, state in ((SECOND, "failed"), (THIRD, "stopped"), (FIRST, "stopped")):
        context.state.save_session(Session(session_id, -1, "0" * 64, state, "/w", None, "2026-11-21T10:00:00.000Z"))
    for session_id in (SECOND, THIRD):  # FIRST has no directory: removed before, its row stays in the journal
        Path(manager.paths.session_dir(session_id)).mkdir(parents=True)
    write = manager._write_meta

    def refuse_third(session_id: str, value: dict[str, Any]) -> None:
        if session_id == THIRD:
            raise OSError(28, "full")
        write(session_id, value)

    monkeypatch.setattr(manager, "_write_meta", refuse_third)
    assert manager.cleanup() == []
    assert manager._meta(SECOND) == {"stopped_at": clock.now()}
    assert manager._meta(THIRD) == {}
    assert manager.end_time(THIRD, {}) == clock.now()  # kept in memory
    assert manager._meta(FIRST) == {}  # a removed session is not brought back
    clock.advance(sessions.RETENTION_SECONDS)
    assert sorted(manager.cleanup()) == [SECOND, THIRD]
    assert manager.cleanup() == []
    assert manager._meta(SECOND) == manager._meta(THIRD) == {}


def test_an_end_written_while_the_cleanup_looked_is_kept(
    manager: sessions.SessionManager, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-539, second pass of the first review: the cleanup reads the meta file without the lock; when `_mark_stopped`
    or `saved` wrote it meanwhile, the end and `saved_at` they wrote stay - the file is read again under the lock."""
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    ended(manager, FIRST)
    written = manager._meta(FIRST)
    manager.saved(FIRST, clock.now())
    first_read = {key: value for key, value in written.items() if key not in ("stopped_at", "saved_at")}
    real = manager._meta
    reads: list[str] = []

    def stale_once(session_id: str) -> dict[str, Any]:
        reads.append(session_id)
        return dict(first_read) if reads.count(session_id) == 1 else real(session_id)

    monkeypatch.setattr(manager, "_meta", stale_once)
    clock.advance(10)
    assert manager.cleanup() == []
    monkeypatch.undo()
    assert manager._meta(FIRST)["stopped_at"] == written["stopped_at"]  # not the cleanup's now
    assert "saved_at" in manager._meta(FIRST)
    assert FIRST not in manager._stopped


def test_a_subagent_needs_no_export(manager: sessions.SessionManager, clock: FakeClock) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    ended(manager, CHILD, depth=1)
    clock.advance(sessions.SAVED_GRACE_SECONDS - 1)
    assert manager.cleanup() == []
    clock.advance(1)
    assert manager.cleanup() == [CHILD]


def test_disk_pressure_removes_oldest_saved_first_and_never_live_suspended_or_unsaved_sessions(
    manager: sessions.SessionManager, clock: FakeClock, capsys: pytest.CaptureFixture[str]
) -> None:
    # oldest end first: THIRD (subagent), FIRST, SECOND; UNSAVED ended between them without its export
    ended(manager, THIRD, depth=1)
    clock.advance(10)
    ended(manager, FIRST)
    clock.advance(10)
    ended(manager, UNSAVED)
    clock.advance(10)
    ended(manager, SECOND)
    manager.create(request(session_id=LIVE))
    manager.start(LIVE)
    manager.create(request(session_id=PAUSED))
    manager.start(PAUSED)
    manager.stop(PAUSED, "suspended")
    clock.advance(10)
    for session_id in (FIRST, SECOND):
        manager.saved(session_id, clock.now())
    # 5 GiB free of 20 is short (below 6 GiB); each removed session frees 1 GiB, so one removal ends the pressure
    disk = manager.disk = Disk(manager.paths.sessions_root, 5 * GIB, per_session=1 * GIB)
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS - 1)
    assert manager.cleanup() == [THIRD]  # only the subagent is past the settle time of its release (its end)
    assert "disk short after cleanup" not in capsys.readouterr().err
    disk.free, disk.dirs = 5 * GIB, None  # short again
    clock.advance(1)
    assert manager.cleanup() == [FIRST]
    assert [exists(manager, item) for item in (SECOND, UNSAVED, LIVE, PAUSED)] == [True] * 4
    disk.free, disk.dirs = 3 * GIB, None  # far below: everything saved goes, the rest stays
    assert manager.cleanup() == [SECOND]
    assert "disk short after cleanup: removed=1 not_saved=1" in capsys.readouterr().err
    assert [exists(manager, item) for item in (UNSAVED, LIVE, PAUSED)] == [True] * 3


def test_under_pressure_a_saved_session_still_waits_the_settle_time(
    manager: sessions.SessionManager, clock: FakeClock
) -> None:
    """The runner seals and caches an export within seconds; a checkpoint that failed after its export is taken again
    within the runner's retry window (8 attempts, 5 s doubling, the last about 635 s after the first): the directory
    stays `PRESSURE_SETTLE_SECONDS` after the export, also while the disk is short."""
    assert sum(5 * 2**attempt for attempt in range(7)) <= sessions.PRESSURE_SETTLE_SECONDS  # 635 s
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB)
    ended(manager, FIRST)
    manager.saved(FIRST, clock.now())
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS - 1)
    assert manager.cleanup() == []
    clock.advance(1)
    assert manager.cleanup() == [FIRST]


def test_a_user_that_cannot_be_removed_keeps_the_session_for_the_next_run(
    manager: sessions.SessionManager, fake_system: FakeSystem, clock: FakeClock
) -> None:
    manager.disk = Disk(manager.paths.sessions_root, 1 * GIB)
    ended(manager, FIRST)
    manager.saved(FIRST, clock.now())
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS)
    fake_system.fail_remove = True
    assert manager.cleanup() == []
    assert FIRST in manager._saved
    fake_system.fail_remove = False
    assert manager.cleanup() == [FIRST]


def test_an_unreadable_file_system_is_not_short(manager: sessions.SessionManager, clock: FakeClock) -> None:
    def broken(path: str) -> tuple[int, int]:
        raise OSError("statvfs failed")

    manager.disk = broken
    assert not manager.short_of_disk()
    ended(manager, FIRST)
    manager.saved(FIRST, clock.now())
    clock.advance(sessions.PRESSURE_SETTLE_SECONDS)
    assert manager.cleanup() == []  # not short: the grace of an hour holds


def test_disk_space_reads_the_file_system(tmp_path: Path) -> None:
    free, total = sessions.disk_space(str(tmp_path))
    found = os.statvfs(tmp_path)
    assert total == found.f_blocks * found.f_frsize
    assert 0 <= free <= total


def test_the_manager_reads_the_disk_of_the_sessions_root(manager: sessions.SessionManager) -> None:
    disk = manager.disk = Disk(manager.paths.sessions_root, 15 * GIB)
    assert not manager.short_of_disk()
    assert disk.calls == [manager.paths.sessions_root]
    assert sessions.SessionManager.__dataclass_fields__["disk"].default is sessions.disk_space


# -- the export route marks the final state ------------------------------------------------------------------------


def stopped_session(manager: sessions.SessionManager, context: ControlContext, clock: FakeClock, **kwargs: Any) -> None:
    build_session(manager, context, FOREVER, state="stopped", **kwargs)
    manager._write_meta(
        FOREVER, {"identity": {"task_id": TASK, "parent_session_id": None, "depth": 0}, "stopped_at": clock.now()}
    )


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """The transcripts here are written just before the export: no settle time (``test_settle.py`` covers it)."""
    monkeypatch.setattr(contexts, "SETTLE_SECONDS", 0.0)


@pytest.mark.usefixtures("quiet")
def test_a_complete_export_after_the_end_marks_the_session_saved(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, clock: FakeClock
) -> None:
    stopped_session(manager, context, clock)
    clock.advance(5)
    reply = control_client.request("POST", f"/v1/sessions/{FOREVER}/context/export", LIMITS)
    assert reply.status == 200
    assert manager._meta(FOREVER)["saved_at"] == clock.now()


@pytest.mark.usefixtures("quiet")
def test_an_export_with_nothing_to_save_marks_the_session_saved(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, clock: FakeClock
) -> None:
    stopped_session(manager, context, clock, claude=None)
    reply = control_client.request("POST", f"/v1/sessions/{FOREVER}/context/export", LIMITS)
    assert (reply.status, reply.json()) == (409, {"error": "state_conflict"})
    assert manager._meta(FOREVER)["saved_at"] == clock.now()


@pytest.mark.usefixtures("quiet")
def test_a_refused_export_marks_nothing(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, clock: FakeClock
) -> None:
    stopped_session(manager, context, clock)
    reply = control_client.request(
        "POST", f"/v1/sessions/{FOREVER}/context/export", {**LIMITS, "transcript_max_bytes": 1}
    )
    assert (reply.status, reply.json()) == (413, {"error": "size_exceeded"})
    assert "saved_at" not in manager._meta(FOREVER)


def test_only_a_stream_handed_out_to_its_last_byte_counts() -> None:
    calls: list[str] = []
    body = context_route._handed_out([b"a", b"b"], lambda: calls.append("done"))
    assert next(body) == b"a"
    body.close()  # the runner went away before the end
    assert calls == []
    assert list(context_route._handed_out([b"a", b"b"], lambda: calls.append("done"))) == [b"a", b"b"]
    assert calls == ["done"]
