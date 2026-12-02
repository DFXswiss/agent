"""U-GST-reconcile (ADR-468): the full walk of a workspace is a rare reconciliation, one walk at a time per process.

File hints are checked by their own tick and never wait for a walk; a change without a hint is reported by the next
reconciliation and by the last pass at the session's end; a start from the index file walks soon; the reconciliations
of all sessions take turns on the one scan worker, and a last pass goes before every waiting reconciliation.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_guest import scanner as scanner_module
from agent_guest import tmux
from agent_guest.apisock import token_sha256
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes.capture import Capture, SessionCapture, WalkTurn
from agent_guest.control_routes.hooks import FILE_HINTS, FileHints
from agent_guest.scanner import Survey, WorkspaceScanner
from agent_guest.state import Session, StateError
from agent_guest.ticker import Ticker
from tests.platform.guest.conftest import SESSION_TOKEN

A = "01a1ee56-5e00-7003-8f1b-340691d99fa1"
B = "01a1ee56-5e00-7003-8f1b-340691d99fa2"
C = "01a1ee56-5e00-7003-8f1b-340691d99fa3"


def terminal() -> tmux.Tmux:
    def run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, "", "")

    return tmux.Tmux(run=run, scope=False)


def workspace(tmp_path: Path, session_id: str) -> Path:
    base = tmp_path / "srv" / session_id
    (base / "work").mkdir(parents=True, exist_ok=True)
    (base / "work" / "kept.txt").write_text("kept\n")
    return base


def save(context: ControlContext, base: Path, session_id: str, state: str = "working") -> Session:
    session = Session(
        id=session_id,
        uid=os.getuid(),
        token_sha256=token_sha256(SESSION_TOKEN),
        state=state,
        workspace=f"{base}/work",
        claude_session_id=None,
        created_at="2026-11-21T10:00:00.000Z",
    )
    context.state.save_session(session)
    return session


def files(context: ControlContext, session_id: str) -> list[tuple[str, str]]:
    records, _ = context.journal.read(0, 1000)
    return [
        (record["body"]["path"], record["body"]["op"])
        for record in records
        if record["kind"] == "session.file" and record["session_id"] == session_id
    ]


def until(condition: Callable[[], object], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def make(context: ControlContext) -> Iterator[Callable[..., Capture]]:
    made: list[Capture] = []

    def build(**kwargs: Any) -> Capture:
        created = Capture(context, terminal(), cpu_time=lambda: 0.0, **kwargs)
        made.append(created)
        return created

    yield build
    for created in made:
        for session_id in list(created.sessions):
            created.agent_ended(session_id)
        created.close()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_reconciliation_interval_is_honoured(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    clock = FakeClock()
    created = make(scan_seconds=3600.0, reconcile_seconds=300.0)
    created.scans.close()
    created.scans = Ticker("agent-guest-scanner", inotify=False, monotonic=clock)
    walks: list[float] = []
    created.scan = lambda session, scanner: walks.append(clock.now)  # type: ignore[method-assign]
    save(context, workspace(tmp_path, A), A)
    created.ensure_scanner(A)  # a baseline: the first reconciliation is due after the interval

    def at(now: float) -> None:
        """Move the clock and wake the worker (a job of its own makes it look at the due times again)."""
        clock.now = now
        done = threading.Event()
        created.scans.schedule("probe", done.set)
        assert done.wait(5)
        time.sleep(0.05)

    at(1299.0)
    assert walks == []
    at(1300.0)
    until(lambda: walks == [1300.0])
    at(1599.0)
    assert walks == [1300.0]
    at(1600.0)
    until(lambda: walks == [1300.0, 1600.0])


def test_a_hint_is_reported_without_a_full_walk(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=0.02, reconcile_seconds=3600.0)
    walks: list[str] = []
    created.scan = lambda session, scanner: walks.append(session.id)  # type: ignore[method-assign]
    base = workspace(tmp_path, A)
    save(context, base, A)
    created.ensure_scanner(A)
    (base / "work" / "hinted.txt").write_text("h\n")
    FILE_HINTS.add(A, f"{base}/work/hinted.txt")
    until(lambda: files(context, A) == [("hinted.txt", "write")])
    assert walks == []
    assert FILE_HINTS.take(A) == []


def test_a_change_without_a_hint_is_reported_by_the_next_reconciliation(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=0.05)
    base = workspace(tmp_path, A)
    save(context, base, A)
    created.ensure_scanner(A)
    (base / "work" / "background.txt").write_text("written by a background job\n")
    until(lambda: files(context, A) == [("background.txt", "write")])


def test_the_last_pass_reports_what_no_hint_and_no_reconciliation_reported(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    created.ensure_scanner(A)
    (base / "work" / "background.txt").write_text("b\n")
    (base / "work" / "kept.txt").unlink()
    time.sleep(0.1)
    assert files(context, A) == []  # no reconciliation is due yet
    created.agent_ended(A)
    # the last pass is a complete walk: the new file and the deletion
    assert files(context, A) == [("background.txt", "write"), ("kept.txt", "delete")]
    assert created.sessions == {}


def test_a_start_from_the_index_reports_what_changed_meanwhile(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """A restart of the control process: the new process attaches again and walks soon, not after the interval."""
    base = workspace(tmp_path, A)
    save(context, base, A)
    before = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    before.ensure_scanner(A)
    before.close()  # the process ends; the index file stays
    (base / "work" / "meanwhile.txt").write_text("m\n")
    after = make(scan_seconds=0.02, reconcile_seconds=3600.0)
    walks: list[str] = []
    original = after.scan

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        walks.append(session.id)
        original(session, scanner)

    after.scan = scan  # type: ignore[method-assign]
    after.ensure_scanner(A)
    until(lambda: files(context, A) == [("meanwhile.txt", "write")])
    assert walks == [A]


def test_two_sessions_never_walk_at_the_same_time(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=0.01)
    active, most = [0], [0]
    walks: list[str] = []
    lock = threading.Lock()

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
        time.sleep(0.01)
        with lock:
            active[0] -= 1
            walks.append(session.id)

    created.scan = scan  # type: ignore[method-assign]
    for session_id in (A, B, C):
        save(context, workspace(tmp_path, session_id), session_id)
        created.ensure_scanner(session_id)
    until(lambda: walks.count(A) >= 3 and walks.count(B) >= 3)
    ender = threading.Thread(target=created.agent_ended, args=(C,))  # a last pass on the thread of its event
    ender.start()
    ender.join(5)
    until(lambda: walks.count(A) >= 6 and walks.count(B) >= 6)
    assert most[0] == 1
    assert C in walks


def test_the_hints_of_one_session_are_served_while_another_walks(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """A walk holds its own scanner; the hint job leaves that scanner's hints for later and serves the next session."""
    created = make(scan_seconds=0.02, reconcile_seconds=0.01)
    walking, release = threading.Event(), threading.Event()

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        if session.id == A and not release.is_set():
            with scanner._lock:  # as WorkspaceScanner.scan holds it for the whole walk
                walking.set()
                release.wait(5)

    created.scan = scan  # type: ignore[method-assign]
    bases = {session_id: workspace(tmp_path, session_id) for session_id in (A, B)}
    for session_id, base in bases.items():
        save(context, base, session_id)
        created.ensure_scanner(session_id)
    try:
        assert walking.wait(5)
        for session_id, base in bases.items():  # A first: the hint job meets the walking scanner before B's
            (base / "work" / "hinted.txt").write_text("h\n")
            FILE_HINTS.add(session_id, f"{base}/work/hinted.txt")
        until(lambda: files(context, B) == [("hinted.txt", "write")])
        assert files(context, A) == []  # A's hint waits for the end of A's walk
        assert not release.is_set()  # B's was reported while the walk of A still ran
    finally:
        release.set()
    until(lambda: files(context, A) == [("hinted.txt", "write")])  # the next tick after the walk


def test_the_hints_of_a_busy_scanner_wait_for_the_next_tick(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    held = created.ensure_scanner(A)
    (base / "work" / "hinted.txt").write_text("h\n")
    FILE_HINTS.add(A, f"{base}/work/hinted.txt")
    with held.scanner._lock:  # its own walk or an import holds the scanner
        assert created._hint_pass() == 3600.0
    assert files(context, A) == []
    assert created._hint_pass() == 3600.0  # the next tick
    assert files(context, A) == [("hinted.txt", "write")]
    assert created._hint_pass() == 3600.0  # nothing queued: nothing to do


def test_a_failed_hint_check_keeps_its_hints_and_the_others_are_served(
    context: ControlContext,
    make: Callable[..., Capture],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    bases = {session_id: workspace(tmp_path, session_id) for session_id in (A, B)}
    for session_id, base in bases.items():
        save(context, base, session_id)
        created.ensure_scanner(session_id)

    def failing(rels: list[str]) -> bool:
        raise OSError("index not writable")

    monkeypatch.setattr(created.sessions[A].scanner, "check_hints", failing)
    for session_id, base in bases.items():  # A first: its failure must not stop B
        (base / "work" / "hinted.txt").write_text("h\n")
        FILE_HINTS.add(session_id, f"{base}/work/hinted.txt")
    assert created._hint_pass() == 3600.0
    assert files(context, B) == [("hinted.txt", "write")]
    assert FILE_HINTS.take(A) == [f"{bases[A]}/work/hinted.txt"]  # kept for the next tick
    assert "agent-guest-control: file hints failed" in capsys.readouterr().err


def test_the_hint_job_leaves_the_hints_of_an_ending_session_to_its_last_pass(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    held = created.ensure_scanner(A)
    hint = f"{base}/work/hinted.txt"

    class Snapshot(dict[str, Any]):
        """The sessions after A ended, but a copy taken just before."""

        def copy(self) -> dict[str, Any]:
            return {A: held}

    with monkeypatch.context() as patch:
        patch.setattr(created, "sessions", Snapshot())
        FILE_HINTS.add(A, hint)
        created._hint_pass()
        assert FILE_HINTS.take(A) == [hint]  # not taken: the last pass takes it


def test_hints_taken_when_the_session_ends_are_checked_by_its_last_pass(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hint job took the hints, then ``agent_ended`` took the capture and its check failed (the last pass holds the
    scanner): the hints go back and the last pass checks them. The hinted change kept mtime and size, so the walk of
    the last pass alone would not report it."""
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    held = created.ensure_scanner(A)
    kept = base / "work" / "kept.txt"
    before = kept.stat()
    kept.write_text("KEPT\n")  # same size
    os.utime(kept, ns=(before.st_atime_ns, before.st_mtime_ns))  # same mtime
    reached = threading.Event()  # agent_ended waits for the hint check, or (without that wait) its last pass is done

    class Hinted(threading.Condition):
        def wait_for(self, predicate: Callable[[], Any], timeout: float | None = None) -> Any:
            if not predicate():
                reached.set()
            return super().wait_for(predicate, timeout)

    created._hinted = Hinted()
    last_pass = created.scan

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        last_pass(session, scanner)
        reached.set()

    created.scan = scan  # type: ignore[method-assign]
    ender = threading.Thread(target=created.agent_ended, args=(A,))  # the event's own thread

    def ending(rels: list[str]) -> bool:
        ender.start()
        assert reached.wait(5)  # agent_ended took the capture while the hint job holds the taken hints
        return False  # its last pass holds the scanner

    monkeypatch.setattr(held.scanner, "check_hints", ending)
    FILE_HINTS.add(A, str(kept))
    created._hint_pass()
    ender.join(5)
    assert not ender.is_alive()
    assert files(context, A) == [("kept.txt", "edit")]
    assert FILE_HINTS.take(A) == []


def test_no_session_is_starved(context: ControlContext, make: Callable[..., Capture], tmp_path: Path) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=0.01)
    walks: list[str] = []
    attached = threading.Event()

    def scan(session: Session, scanner: WorkspaceScanner) -> None:
        if attached.is_set():
            walks.append(session.id)
            time.sleep(0.02)  # each walk takes longer than the interval: every job is always due

    created.scan = scan  # type: ignore[method-assign]
    for session_id in (A, B, C):
        save(context, workspace(tmp_path, session_id), session_id)
        created.ensure_scanner(session_id)
    attached.set()
    until(lambda: min(walks.count(A), walks.count(B), walks.count(C)) >= 3)
    # the due order is the order of the sessions: every walk of one session is followed by the others' before its next
    first = walks[:9]
    for index in range(len(first) - 2):
        assert len(set(first[index : index + 3])) == 3, first


def test_a_last_pass_goes_before_every_waiting_reconciliation(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """The test holds the one turn as a running walk does; A's reconciliation waits for it first, B's last pass later.
    When the turn is free, the last pass walks before the reconciliation that waited longer."""
    created = make(scan_seconds=3600.0, reconcile_seconds=0.01)
    walks: list[str] = []
    created.scan = lambda session, scanner: walks.append(session.id)  # type: ignore[method-assign]
    for session_id in (A, B):
        save(context, workspace(tmp_path, session_id), session_id)
        created.ensure_scanner(session_id)
    assert created.scans.cancel(created.sessions[B])  # only A reconciles here
    ender = threading.Thread(target=created.agent_ended, args=(B,))
    with created.walks.turn():
        walks.clear()
        time.sleep(0.05)  # A's reconciliation is due and the worker waits for the turn with it
        ender.start()
        until(lambda: created.walks._urgent == 1)  # B's last pass waits as well
    ender.join(5)
    until(lambda: A in walks)
    assert walks[:2] == [B, A], walks
    assert B not in created.sessions


def test_a_reconciliation_of_an_ending_session_gives_up_instead_of_walking(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=0.01)
    walks: list[str] = []
    created.scan = lambda session, scanner: walks.append(session.id)  # type: ignore[method-assign]
    save(context, workspace(tmp_path, A), A)
    created.ensure_scanner(A)
    ender = threading.Thread(target=created.agent_ended, args=(A,))
    with created.walks.turn():
        walks.clear()
        time.sleep(0.05)  # A's reconciliation waits for the turn
        ender.start()
        until(lambda: created.walks._urgent == 1)  # the last pass waits; the waiting reconciliation gave up
        time.sleep(0.05)
    ender.join(5)
    assert walks == [A]  # only the last pass walked


def test_the_events_of_other_sessions_never_wait_for_a_walk(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """A walk runs and C's baseline waits for its turn: B's PostToolUse report and the capture lock are free."""
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, B)
    save(context, base, B)
    created.ensure_scanner(B)
    save(context, workspace(tmp_path, C), C)
    starter = threading.Thread(target=created.ensure_scanner, args=(C,))
    with created.walks.turn():  # a walk runs
        starter.start()
        until(lambda: created.walks._urgent == 1)  # C's baseline waits
        (base / "work" / "written.txt").write_text("w\n")
        started = time.monotonic()
        assert created.file_written(B, "written.txt", "write") is True
        with created._lock:
            pass
        assert time.monotonic() - started < 0.5
        assert C not in created.sessions
    starter.join(5)
    assert C in created.sessions


def test_an_op_attaches_other_sessions_without_waiting_for_their_baseline(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """After a restart C runs without capture and without an index: B's op asks for C's attach, which needs a baseline
    behind the running walk; the op answers at once and C is attached by a job of the scan worker."""
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    capture_routes.install(context, created)
    base = workspace(tmp_path, B)
    save(context, base, B)
    created.ensure_scanner(B)
    save(context, workspace(tmp_path, C), C)
    (base / "work" / "written.txt").write_text("w\n")
    args = {"session_id": B, "path": "written.txt", "op": "write"}
    with created.walks.turn():  # a walk runs
        started = time.monotonic()
        assert capture_routes.file_written(context, args) == {"reported": True}
        assert time.monotonic() - started < 0.5
        until(lambda: C in created._starting)  # C's attach waits for its baseline on the scan worker
        created.attach_running()  # a start in progress is left to it: no second start, no wait
        assert time.monotonic() - started < 0.5
    until(lambda: C in created.sessions)
    assert created.sessions[C].follower is not None
    vars(context).pop("_capture")


def test_concurrent_starts_of_one_session_share_one_scanner(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    save(context, workspace(tmp_path, A), A)
    got: list[object] = []
    starters = [threading.Thread(target=lambda: got.append(created.ensure_scanner(A))) for _ in range(3)]
    with created.walks.turn():
        for starter in starters:
            starter.start()
        until(lambda: created.walks._urgent == 1)  # one start walks the baseline, the others wait for it
        time.sleep(0.05)
        assert got == []
    for starter in starters:
        starter.join(5)
    assert len(got) == 3
    assert got[0] is got[1] is got[2] is created.sessions[A]


def test_the_end_of_a_session_waits_for_its_start_in_progress(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    walks: list[str] = []
    created.scan = lambda session, scanner: walks.append(session.id)  # type: ignore[method-assign]
    save(context, workspace(tmp_path, A), A)
    starter = threading.Thread(target=created.ensure_scanner, args=(A,))
    ender = threading.Thread(target=created.agent_ended, args=(A,))
    with created.walks.turn():
        starter.start()
        until(lambda: A in created._starting)  # the baseline waits for its turn
        ender.start()
        time.sleep(0.05)
        assert walks == []  # the end waits for the start, not past it
    starter.join(5)
    ender.join(5)
    assert walks == [A]  # then the last pass of the started capture
    assert created.sessions == {}


def test_a_failed_start_lets_the_next_caller_start_again(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    save(context, workspace(tmp_path, A), A)
    original = WorkspaceScanner.start
    calls: list[int] = []

    def start(self: WorkspaceScanner, walking: Callable[[], Any]) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("index not writable")
        return original(self, walking)

    monkeypatch.setattr(WorkspaceScanner, "start", start)
    with pytest.raises(OSError, match="index not writable"):
        created.ensure_scanner(A)
    assert created._starting == {}
    assert created.ensure_scanner(A) is created.sessions[A]


def test_a_start_that_ends_after_the_process_stopped_attaches_nothing(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    save(context, workspace(tmp_path, A), A)
    failed: list[BaseException] = []

    def start() -> None:
        try:
            created.ensure_scanner(A)
        except StateError as error:
            failed.append(error)

    starter = threading.Thread(target=start)
    with created.walks.turn():
        starter.start()
        until(lambda: created.walks._urgent == 1)
        created.close()
    starter.join(5)
    assert [str(error) for error in failed] == ["not_found"]
    assert created.sessions == {}
    assert created._starting == {}


def test_a_capture_that_ended_while_it_started_gets_no_follower(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    save(context, workspace(tmp_path, A), A, state="agent_starting")
    original = created.ensure_scanner

    def ended_meanwhile(session_id: str) -> SessionCapture:
        capture = original(session_id)
        created.agent_ended(session_id)
        return capture

    monkeypatch.setattr(created, "ensure_scanner", ended_meanwhile)
    created.agent_starting(A)
    assert created.sessions == {}
    assert created.follows._jobs == {}


def test_an_import_without_capture_waits_for_a_start_in_progress(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    created = make(scan_seconds=3600.0, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    imported: list[bool] = []
    starter = threading.Thread(target=created.ensure_scanner, args=(A,))
    transient = WorkspaceScanner(context.journal, A, str(base), os.getuid())

    def importing() -> None:
        with created._transient(transient, "repos/o/r", Survey({})):
            imported.append(A in created.sessions)

    importer = threading.Thread(target=importing)
    with created.walks.turn():
        starter.start()
        until(lambda: A in created._starting)
        importer.start()
        time.sleep(0.05)
        assert imported == []  # the import waits for the start
    starter.join(5)
    importer.join(5)
    assert imported == [True]  # and then the running capture adopts it
    assert transient.walked_bytes is None  # the transient scanner never started a baseline of its own
    assert created._starting == {}


def test_a_waiting_turn_gives_up_when_it_is_aborted() -> None:
    turn = WalkTurn()
    stop = threading.Event()
    granted: list[bool] = []

    def wait() -> None:
        with turn.turn(abort=stop.is_set) as got:
            granted.append(got)

    with turn.turn() as holding:
        assert holding is True
        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.05)
        assert granted == []
        stop.set()
        turn.wake()
        waiter.join(5)
        assert granted == [False]
        assert turn._walking  # the holder keeps its turn
    assert not turn._walking


def test_a_start_during_a_pending_last_pass_waits_for_the_index_it_writes(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """A rerun ends the agent while the session stays running: a start of the session (an op, an import) while the
    last pass waits for its turn must not load the old index and report the same change a second time."""
    created = make(scan_seconds=0.02, reconcile_seconds=3600.0)
    base = workspace(tmp_path, A)
    save(context, base, A)
    created.ensure_scanner(A)
    (base / "work" / "background.txt").write_text("b\n")
    ender = threading.Thread(target=created.agent_ended, args=(A,))
    starter = threading.Thread(target=created.ensure_scanner, args=(A,))
    with created.walks.turn():  # another walk runs
        ender.start()
        until(lambda: created.walks._urgent == 1)  # the last pass waits for its turn
        starter.start()
        time.sleep(0.05)
        assert A not in created.sessions  # the start waits for the last pass
    ender.join(5)
    starter.join(5)
    assert A in created.sessions
    time.sleep(0.2)  # the new capture's first pass (from the index the last pass wrote)
    assert files(context, A) == [("background.txt", "write")]  # once


def test_a_reconciliation_waits_while_an_urgent_turn_is_pending() -> None:
    """No walk runs, but a last pass or a baseline is about to take the turn: a reconciliation does not go first."""
    turn = WalkTurn()
    granted = threading.Event()

    def reconcile() -> None:
        with turn.turn():
            granted.set()

    with turn._ready:
        turn._urgent = 1  # an urgent turn is pending
    waiter = threading.Thread(target=reconcile)
    waiter.start()
    assert not granted.wait(0.1)
    with turn._ready:
        turn._urgent = 0  # it walked and is done
    turn.wake()
    waiter.join(5)
    assert granted.is_set()


def test_the_job_of_an_ending_session_does_not_stall_its_last_pass(
    context: ControlContext, make: Callable[..., Capture], tmp_path: Path
) -> None:
    """The last pass waits for its turn; meanwhile the session's own job wakes, finds the session ended and asks for
    its end too: that request returns at once, so the last pass never waits for the job (``Ticker.cancel``, 5 s)."""
    created = make(scan_seconds=3600.0, reconcile_seconds=0.3)
    session = save(context, workspace(tmp_path, A), A)
    created.ensure_scanner(A)
    ender = threading.Thread(target=created.agent_ended, args=(A,))
    with created.walks.turn():  # another walk runs
        ender.start()
        until(lambda: created.walks._urgent == 1)  # the last pass waits
        context.state.save_session(replace(session, state="stopped"))
        time.sleep(0.5)  # the job is due: it sees the end and calls agent_ended, which returns at once
        started = time.monotonic()
        created.agent_ended(A)  # the same from any other thread
        assert time.monotonic() - started < 0.5
    started = time.monotonic()
    ender.join(5)
    assert time.monotonic() - started < 2.0
    assert created.sessions == {}
    assert created._starting == {}
    assert created._ending == set()


def test_a_turn_is_granted_only_when_it_is_free() -> None:
    """An abort that turns false again after it ended the wait never adds a second walk."""
    turn = WalkTurn()
    answers = iter([True])

    def flip() -> bool:
        return next(answers, False)

    with turn.turn():
        with turn.turn(abort=flip) as granted:
            assert granted is False
        assert turn._walking


def test_hints_put_back_go_first_and_beyond_the_limit() -> None:
    hints = FileHints(limit=2)
    hints.add(A, "/w/a")
    hints.add(A, "/w/b")
    taken = hints.take(A)
    hints.add(A, "/w/c")
    hints.add(A, "/w/d")
    hints.add(A, "/w/b")
    hints.put_back(A, taken)
    assert hints.take(A) == ["/w/a", "/w/b", "/w/c", "/w/d"]
    hints.put_back(B, ["/w/e"])
    assert hints.take(B) == ["/w/e"]


def test_an_urgent_turn_goes_before_a_waiting_one() -> None:
    turn = WalkTurn()
    order: list[str] = []
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with turn.turn():
            holding.set()
            release.wait(5)
            order.append("running")

    def walk(name: str, urgent: bool) -> None:
        with turn.turn(urgent=urgent):
            order.append(name)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    waiting = threading.Thread(target=walk, args=("reconciliation", False))
    waiting.start()
    time.sleep(0.05)
    urgent = threading.Thread(target=walk, args=("last pass", True))
    urgent.start()
    until(lambda: turn._urgent == 1)
    release.set()
    for thread in (holder, waiting, urgent):
        thread.join(5)
    assert order == ["running", "last pass", "reconciliation"]
    assert turn._urgent == 0
    assert not turn._walking


def test_the_scanner_reports_whether_it_started_from_its_index(context: ControlContext, tmp_path: Path) -> None:
    base = workspace(tmp_path, A)
    assert WorkspaceScanner(context.journal, A, str(base), os.getuid()).start() is False  # the baseline
    assert WorkspaceScanner(context.journal, A, str(base), os.getuid()).start() is True  # the index file


def test_check_hints_never_waits_and_skips_paths_check_refuses(context: ControlContext, tmp_path: Path) -> None:
    base = workspace(tmp_path, A)
    scanner = WorkspaceScanner(context.journal, A, str(base), os.getuid())
    scanner.start()
    (base / "work" / "a.txt").write_text("a\n")
    with scanner._lock:
        started = time.monotonic()
        assert scanner.check_hints(["a.txt"]) is False
        assert time.monotonic() - started < 0.5
    assert files(context, A) == []
    assert scanner.check_hints(["../escape.txt", "node_modules/x.js", "a.txt"]) is True
    assert files(context, A) == [("a.txt", "write")]
    assert not scanner.busy()


def test_the_default_interval_is_the_scanners(context: ControlContext) -> None:
    assert Capture(context, terminal()).reconcile_seconds == scanner_module.RECONCILE_SECONDS == 300.0
