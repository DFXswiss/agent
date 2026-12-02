"""U-GST-idle-cost (HOT-55): a session that waits for a prompt costs the control process (almost) nothing.

The workspace scanner walks once after the session became idle and then not again until it leaves the idle state; a
long walk stretches the wait (``SCAN_SHARE``); the transcript follower backs off while nobody writes; the metrics take
the workspace size from the scanner's last walk instead of walking again; an ack touches only the new records.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agent_guest import metrics, tmux, transcript
from agent_guest.apisock import token_sha256
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes.capture import Capture
from agent_guest.journal import Journal
from agent_guest.scanner import WorkspaceScanner
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_TOKEN, FakeClock

SID = "01a1ee56-5e00-7003-8f1b-340691d99f03"


@pytest.fixture
def base(tmp_path: Path) -> Path:
    path = tmp_path / "srv" / SID
    (path / "work").mkdir(parents=True)
    (path / "work" / "a.txt").write_text("12345")
    (path / "work" / "b.txt").write_text("123")
    return path


def save(context: ControlContext, base: Path, state: str) -> Session:
    session = Session(
        id=SID,
        uid=os.getuid(),
        token_sha256=token_sha256(SESSION_TOKEN),
        state=state,
        workspace=f"{base}/work",
        claude_session_id=None,
        created_at="2026-11-21T10:00:00.000Z",
    )
    context.state.save_session(session)
    return session


class Clock:
    """A monotonic clock that a scan advances by ``step`` seconds."""

    def __init__(self) -> None:
        self.value = 1000.0
        self.step = 0.0

    def __call__(self) -> float:
        return self.value


@pytest.fixture
def capture(context: ControlContext) -> Iterator[tuple[Capture, Clock, list[str]]]:
    clock = Clock()
    created = Capture(context, tmux.Tmux(run=lambda *a, **k: None, scope=False), monotonic=clock, scan_seconds=0.01)
    scans: list[str] = []

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        scans.append(context.state.session(session.id).state)  # type: ignore[union-attr]
        clock.value += clock.step

    created.scan = scan  # type: ignore[method-assign]
    capture_routes.install(context, created)
    yield created, clock, scans
    for session_id in list(created.sessions):
        created.agent_ended(session_id)


def until(condition: Callable[[], object], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def test_an_idle_session_is_scanned_once_and_then_not_until_it_works_again(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, _, scans = capture
    session = save(context, base, "working")
    created.ensure_scanner(SID)
    until(lambda: len(scans) >= 3)
    context.state.save_session(replace(session, state="idle"))
    until(lambda: "idle" in scans)
    time.sleep(0.2)  # twenty intervals: one pass after the turn ended, no more
    assert scans.count("idle") == 1
    context.state.save_session(replace(session, state="working"))
    count = len(scans)
    until(lambda: len(scans) >= count + 2)


def test_a_long_walk_stretches_the_wait(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, clock, scans = capture
    clock.step = 1.0  # every walk takes a second: the next waits SCAN_SHARE seconds
    save(context, base, "working")
    created.ensure_scanner(SID)
    until(lambda: len(scans) >= 1)
    time.sleep(0.3)  # thirty intervals of scan_seconds
    assert len(scans) == 1
    assert capture_routes.SCAN_SHARE == 10


def test_running_capture_never_creates_one(context: ControlContext, base: Path) -> None:
    assert capture_routes.running_capture(context, SID) is None  # no capture in this process yet
    assert "_capture" not in vars(context)


def test_the_metrics_take_the_workspace_size_from_the_last_walk(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path, tmp_path: Path
) -> None:
    created, _, _ = capture
    session = save(context, base, "idle")
    held = created.ensure_scanner(SID)
    assert capture_routes.running_capture(context, SID) is held
    assert capture_routes.running_capture(context, "01a1ee56-5e00-7003-8f1b-340691d99f04") is None
    collector = metrics.Collector(metrics.Sources(root_fs=str(tmp_path)))
    held.scanner.walked_bytes = 777  # no walk of its own: the scanner's figure
    assert collector.workspace_bytes(context, session) == 777
    held.scanner.walked_bytes = None  # before the first pass: one walk of its own
    assert collector.workspace_bytes(context, session) == 8


def test_a_scan_records_the_bytes_it_walked(context: ControlContext, base: Path) -> None:
    scanner = WorkspaceScanner(context.journal, SID, str(base), os.getuid())
    assert scanner.walked_bytes is None
    scanner.start()
    scanner.scan()
    assert scanner.walked_bytes == 8
    (base / "work" / "c.txt").write_text("1234567890")
    scanner.scan()
    assert scanner.walked_bytes == 18


def test_the_transcript_follower_backs_off_while_nobody_writes(context: ControlContext, base: Path) -> None:
    now = [100.0]
    follower = transcript.TranscriptFollower(
        context.journal, context.state, SID, str(base), os.getuid(), monotonic=lambda: now[0], poll=0.2
    )
    assert follower.next_wait(0.2) == 0.2  # written to just now
    now[0] += transcript.ACTIVE_SECONDS
    assert follower.next_wait(0.2) == 0.4
    assert follower.next_wait(1.6) == transcript.QUIET_POLL_SECONDS
    assert follower.next_wait(transcript.QUIET_POLL_SECONDS) == transcript.QUIET_POLL_SECONDS
    follower._deferred.append(transcript._Deferred(transcript.Record("session.tool", {}, "k", True), 0.0))
    assert follower.next_wait(2.0) == 0.2  # a record waits for its hook: keep the short poll
    slow = transcript.TranscriptFollower(
        context.journal, context.state, SID, str(base), os.getuid(), monotonic=lambda: now[0] + 99, poll=5.0
    )
    assert slow.next_wait(5.0) == 5.0  # a poll longer than the quiet wait stays as it is


def test_the_follower_thread_uses_the_backoff(context: ControlContext, base: Path) -> None:
    follower = transcript.TranscriptFollower(context.journal, context.state, SID, str(base), os.getuid(), poll=0.01)
    waits: list[float] = []
    original = follower.next_wait

    def record(wait: float) -> float:
        waits.append(wait)
        return original(wait)

    follower.next_wait = record  # type: ignore[method-assign]
    follower._last_data -= transcript.ACTIVE_SECONDS
    follower.start()
    until(lambda: len(waits) >= 3)
    follower.stop(final=False)
    assert waits[:3] == [0.01, 0.02, 0.04]


def test_an_ack_touches_only_the_records_after_the_last_ack(journal: Journal, clock: FakeClock) -> None:
    for _ in range(6):
        journal.append("guest.error", {"code": "scanner_failed"})
    journal.ack(3)
    first = clock.now()
    clock.advance(10)
    journal.ack(2)  # behind the last ack: nothing changes
    journal.ack(3)
    journal.ack(5)
    rows = dict(journal._db.execute("SELECT seq, acked_at FROM journal").fetchall())
    assert [rows[seq] for seq in range(1, 4)] == [first] * 3
    assert [rows[seq] for seq in (4, 5)] == [first + 10] * 2
    assert rows[6] is None
    assert journal._acked == 5


def test_a_failed_ack_is_repeated_in_full(journal: Journal, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(3):
        journal.append("guest.error", {"code": "scanner_failed"})
    original = journal.after_commit

    def boom(callback: Callable[[], None]) -> None:
        original(callback)
        raise RuntimeError("commit failed")

    monkeypatch.setattr(journal, "after_commit", boom)
    with pytest.raises(RuntimeError, match="commit failed"):
        journal.ack(2)
    monkeypatch.undo()
    assert journal._acked == 0
    assert journal._db.execute("SELECT count(*) FROM journal WHERE acked_at IS NOT NULL").fetchone()[0] == 0
    journal.ack(2)
    assert journal._db.execute("SELECT count(*) FROM journal WHERE acked_at IS NOT NULL").fetchone()[0] == 2
