"""U-GST-idle-cost (HOT-55): a session that waits for a prompt costs the control process (almost) nothing.

The workspace scanner walks once after the session became idle and then not again until it leaves the idle state; a
long walk stretches the wait (``SCAN_SHARE``); the transcript follower backs off while nobody writes; the metrics take
the workspace size from the scanner's last walk instead of walking again; an ack touches only the new records.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
import time
import types
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_guest import metrics, tmux, transcript
from agent_guest.apisock import token_sha256
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes.capture import Capture
from agent_guest.journal import Journal, JournalError
from agent_guest.scanner import WorkspaceScanner
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_TOKEN, FakeClock

SID = "01a1ee56-5e00-7003-8f1b-340691d99f03"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f04"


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
    """A monotonic clock that a scan advances by ``step`` seconds, and the scanner thread's CPU clock that it advances
    by ``cpu_step`` seconds (a walk that waits for a lock moves the first, not the second)."""

    def __init__(self) -> None:
        self.value = 1000.0
        self.step = 0.0
        self.cpu = 5.0
        self.cpu_step = 0.0

    def __call__(self) -> float:
        return self.value

    def cpu_time(self) -> float:
        return self.cpu


@pytest.fixture
def capture(context: ControlContext) -> Iterator[tuple[Capture, Clock, list[str]]]:
    clock = Clock()

    def run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, "", "")

    tmux_double = tmux.Tmux(run=run, scope=False)
    created = Capture(
        context, tmux_double, monotonic=clock, scan_seconds=0.01, reconcile_seconds=0.01, cpu_time=clock.cpu_time
    )
    scans: list[str] = []

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        scans.append(context.state.session(session.id).state)  # type: ignore[union-attr]
        clock.value += clock.step
        clock.cpu += clock.cpu_step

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


def test_a_turn_between_two_wakes_is_scanned_by_the_transcript_it_wrote(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, _, scans = capture
    save(context, base, "idle")
    held = created.ensure_scanner(SID)
    until(lambda: len(scans) >= 1)
    time.sleep(0.1)
    assert len(scans) == 1  # idle, nothing read: no second pass
    follower = types.SimpleNamespace(lines_read=0)
    held.follower = follower  # type: ignore[assignment]
    time.sleep(0.1)
    assert len(scans) == 1  # a follower that read nothing changes nothing
    follower.lines_read = 7  # a whole turn came and went while the scanner slept: the session still looks idle
    until(lambda: len(scans) >= 2)
    time.sleep(0.1)
    held.follower = None
    assert scans == ["idle", "idle"]


def test_running_capture_does_not_wait_for_the_capture_lock(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, _, _ = capture
    save(context, base, "idle")
    held = created.ensure_scanner(SID)
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with created._lock:  # a first walk or an import holds it for seconds
            locked.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    locked.wait(5)
    try:
        started = time.monotonic()
        assert capture_routes.running_capture(context, SID) is held
        assert time.monotonic() - started < 0.5
    finally:
        release.set()
        holder.join(5)


def test_a_long_walk_stretches_the_wait(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, clock, scans = capture
    clock.cpu_step = 1.0  # every walk costs a second of CPU: the next waits SCAN_SHARE seconds
    save(context, base, "working")
    created.ensure_scanner(SID)
    until(lambda: len(scans) >= 1)
    time.sleep(0.3)  # thirty intervals of reconcile_seconds
    assert len(scans) == 1
    assert capture_routes.SCAN_SHARE == 10


def test_waiting_during_a_walk_does_not_stretch_the_wait(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    created, clock, scans = capture
    clock.step = 100.0  # each walk spends 100 s waiting for the scanner lock or the CPU, but no CPU of its own
    save(context, base, "working")
    created.ensure_scanner(SID)
    until(lambda: len(scans) >= 5)  # passes every reconcile_seconds as before


def test_a_busy_scanner_is_skipped_and_scanned_later(
    context: ControlContext, capture: tuple[Capture, Clock, list[str]], base: Path
) -> None:
    """An import holds one session's scanner for seconds (``materializing``): the one scanners' thread does not wait
    for it, it comes back (review of #424)."""
    created, _, scans = capture
    save(context, base, "working")
    held = created.ensure_scanner(SID)
    with held.scanner._lock:
        before = len(scans)  # a first pass may have run before the lock was taken
        assert held.scanner.busy()
        time.sleep(0.1)  # ten intervals of scan_seconds (the retry of a busy scanner)
        assert len(scans) == before
    assert not held.scanner.busy()
    until(lambda: len(scans) > before)


def test_the_default_walk_clock_is_the_thread_cpu_time(context: ControlContext) -> None:
    assert Capture(context, tmux.Tmux(scope=False)).cpu_time is time.thread_time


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
    walked: list[int | None] = [scanner.walked_bytes]
    scanner.start()
    walked.append(scanner.walked_bytes)  # the baseline walked the tree (ADR-468: the first reconciliation is late)
    (base / "work" / "d.txt").write_text("12")
    scanner.scan()
    walked.append(scanner.walked_bytes)
    (base / "work" / "c.txt").write_text("1234567890")
    scanner.scan()
    walked.append(scanner.walked_bytes)
    assert walked == [None, 8, 10, 20]
    indexed = WorkspaceScanner(context.journal, SID, str(base), os.getuid())
    indexed.start()
    assert indexed.walked_bytes is None  # from the index: nothing walked yet


def test_the_transcript_follower_backs_off_while_nobody_writes(context: ControlContext, base: Path) -> None:
    session = save(context, base, "working")
    now = [100.0]
    follower = transcript.TranscriptFollower(
        context.journal, context.state, SID, str(base), os.getuid(), monotonic=lambda: now[0], poll=0.2
    )
    assert follower.next_wait(0.2) == 0.2  # written to just now
    now[0] += transcript.ACTIVE_SECONDS
    # A working session keeps the short poll however long it was silent: its final message may come after a long
    # silence, and the runner reads it 2 s after the turn ended.
    assert follower.next_wait(2.0) == 0.2
    context.state.save_session(replace(session, state="idle"))
    follower.reader.more = True  # a long line read in part: the rest follows at once
    assert follower.next_wait(2.0) == 0.2
    follower.reader.more = False
    assert follower.next_wait(0.2) == 0.4
    assert follower.next_wait(0.0) == 0.4  # never below the poll before doubling
    assert follower.next_wait(1.6) == transcript.QUIET_POLL_SECONDS
    assert follower.next_wait(transcript.QUIET_POLL_SECONDS) == transcript.QUIET_POLL_SECONDS
    follower._deferred.append(transcript._Deferred(transcript.Record("session.tool", {}, "k", True), 0.0))
    assert follower.next_wait(2.0) == 0.2  # a record waits for its hook: keep the short poll
    slow = transcript.TranscriptFollower(
        context.journal, context.state, SID, str(base), os.getuid(), monotonic=lambda: now[0], poll=5.0
    )
    now[0] += transcript.ACTIVE_SECONDS  # quiet: the backoff applies
    assert slow.next_wait(1.0) == 5.0  # a poll longer than the quiet wait stays as it is
    assert slow.next_wait(5.0) == 5.0
    gone = transcript.TranscriptFollower(
        context.journal, context.state, OTHER, str(base), os.getuid(), monotonic=lambda: now[0], poll=0.2
    )
    now[0] += transcript.ACTIVE_SECONDS
    assert gone.next_wait(2.0) == 0.2  # no session state: no backoff


def test_the_follower_thread_uses_the_backoff(context: ControlContext, base: Path) -> None:
    save(context, base, "idle")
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
    journal._acked = 0  # a restarted process: acknowledged records keep their time
    clock.advance(10)
    journal.ack(6)
    rows = dict(journal._db.execute("SELECT seq, acked_at FROM journal").fetchall())
    assert [rows[seq] for seq in range(1, 7)] == [first] * 3 + [first + 10] * 2 + [first + 20]


def test_an_ack_reads_no_row_at_or_before_the_last_ack(journal: Journal) -> None:
    for _ in range(4):
        journal.append("guest.error", {"code": "scanner_failed"})
    journal.ack(2)
    journal._db.execute("UPDATE journal SET acked_at = NULL WHERE seq = 1")  # visible only to an unbounded update
    journal.ack(4)
    rows = dict(journal._db.execute("SELECT seq, acked_at FROM journal").fetchall())
    assert rows[1] is None
    assert all(rows[seq] is not None for seq in (2, 3, 4))


def test_an_ack_beyond_the_head_is_refused(journal: Journal) -> None:
    journal.append("guest.error", {"code": "scanner_failed"})
    with pytest.raises(JournalError, match="state_conflict"):
        journal.ack(2)
    assert journal._acked == 0


class FailingCommit:
    """The journal's connection, with a COMMIT that fails once."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.failed = False

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "COMMIT" and not self.failed:
            self.failed = True
            raise sqlite3.OperationalError("disk I/O error")
        return self.db.execute(sql, *args)


def test_a_failed_ack_is_repeated_in_full(journal: Journal, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(3):
        journal.append("guest.error", {"code": "scanner_failed"})
    db = journal._db
    monkeypatch.setattr(journal, "_db", FailingCommit(db))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        journal.ack(2)
    monkeypatch.undo()
    assert journal._acked == 0
    assert db.execute("SELECT count(*) FROM journal WHERE acked_at IS NOT NULL").fetchone()[0] == 0
    journal.ack(2)
    assert db.execute("SELECT count(*) FROM journal WHERE acked_at IS NOT NULL").fetchone()[0] == 2
    assert journal._acked == 2


def test_a_repeated_ack_opens_no_transaction(journal: Journal, monkeypatch: pytest.MonkeyPatch) -> None:
    journal.append("guest.error", {"code": "scanner_failed"})
    journal.ack(1)

    def refused() -> None:
        raise AssertionError("a transaction was opened")

    monkeypatch.setattr(journal, "transaction", refused)
    journal.ack(1)
    journal.ack(0)
