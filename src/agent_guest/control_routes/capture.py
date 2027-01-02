"""Capture of transcript and workspace at the session lifecycle (05-runner.md sections 5.5, 6.4; GST-05; E-46).

The session is captured as text only (E-46): the transcript of Claude Code and the changed files. The terminal pane
is never recorded, piped or copied.

Attached through ``SESSION_EVENTS`` of GST-02 (``sessions.py``), no change to the session manager:

* ``sandbox_ready`` - the workspace scanner starts (index file or baseline, ``scanner.py``) with its reconciliation
  job on the one scan worker of the process (``Capture.scans``, ``ticker.py``); a baseline waits for its turn like
  every full walk (``WalkTurn``), outside ``Capture._lock``, so no event or op of another session waits for a walk

The workspace of a session changes through the session's own reports (PostToolUse ``capture.file_written`` at once,
the file hints of ``control_routes/hooks.py:FILE_HINTS``) and through platform imports (``import_guard``); the full
walk is the control process's own check that misses nothing beyond them, so it is rare:

* hints - one job of all sessions on the hint thread (``Capture.hints``) checks the file hints every
  ``SCAN_SECONDS`` (``WorkspaceScanner.check_hints``); a scanner that a walk or an import holds keeps its hints for
  the next tick, so a hint never waits behind a walk of its own or of another session
* walks - one at a time in the process (``WalkTurn``): the start baseline, a first pass ``SCAN_SECONDS`` after a
  start from an index file (a restart of the control process, a resumed session), a reconciliation every
  ``reconcile_seconds`` (``AGENT_GUEST_RECONCILE_SECONDS``, default ``RECONCILE_SECONDS``) and the last pass at
  ``agent_ended``. The reconciliations of all sessions are jobs of the one scan worker (``scans``), due in the order
  of their due times, so none is starved; a session that waits for a prompt (``QUIET_STATES``) is reconciled once
  and then only after its transcript grew or it works again, and a long walk stretches the wait (``SCAN_SHARE``).
  A last pass or a baseline goes before every reconciliation that waits for its turn, and a reconciliation of the
  ending session that waits gives up: a last pass waits at most for the one walk running at that moment (with an
  import into that walk's session, which holds the session's scanner for its pre-scan and move) and for the last
  passes and baselines of sessions that end or start at the same time. A last pass holds the session's start
  (``_starting``) until it is done, so a start or an import of the session meanwhile waits for the index it writes.
  The pre-scan of an import
  (``WorkspaceScanner.materializing``, ADR-057) belongs to the import, which the platform requests, and does not take
  a turn; the baseline of an import into a session without capture does.
* ``agent_starting`` - the tmux session exists: the transcript follower (``transcript.py``) of this run starts on the
  one followers' thread (``Capture.follows``); the transcript file names the Claude session (``transcript.tui_up``);
  the move to ``prompt_delivering`` is the delivery watcher's alone (``delivery.py``: TUI up and platform tools
  listed, HOT-09)
* ``agent_ended`` - the pane command ended (exit, stop, suspend, failure): the follower reads and writes what is
  left, the scanner makes a last pass; everything of the session stops

api.sock op ``capture.file_written {session_id, path, op}`` (the PostToolUse addon ``hook_addons/file_changes.py``)
reports one written file at once: ``path`` absolute or relative to the workspace, lexically inside it, ``op``
``write`` or ``edit`` -> ``{"reported": bool}``. Unknown or inactive sessions answer ``not_found``, malformed
arguments ``request_invalid``.

``import_guard(session)`` is the ``guard`` of ``files.import_tar`` (``files/import``: ``github.checkout`` and every
other platform import): the imported tree becomes the baseline of the session's scanner (``scanner.py``
``materializing``) - the running one, or for a session without capture (suspended, stopping) one that loads and
writes the index file while it holds the session's start (``Capture._starting``: a start of the capture waits for
it), so a later start does not report the import either.

A restart of ``agent-guest-control`` loses the threads; the capture of a session that is still running is attached
again at once by the start-up hook ``STARTUP`` of the restarted process (KOR-02, ``Capture.attach_running``), and
by every later event or op through a job of the scan worker (``Capture.attach_later``: the event or op does not wait
for a baseline walk of another session): the follower reads the transcript again and skips what the journal already
holds, the scanner reports what changed since its index was written (its first pass ``SCAN_SECONDS`` after the
start).

The start-up hook also removes what an older guest image recorded (``purge_recordings``, E-46): the recording file
``<session base>/terminal.cast`` of every session directory and the FIFO directory of its terminal recorder. The
journal records of the removed kind are deleted when the journal opens (``journal.REMOVED_KINDS``).
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from agent_guest import files, sessions, shown, tmux
from agent_guest.control import ControlContext
from agent_guest.control_routes.hooks import FILE_HINTS
from agent_guest.policy import JS_WHITESPACE, lexical
from agent_guest.scanner import RECONCILE_SECONDS, SCAN_SECONDS, Survey, WorkspaceScanner
from agent_guest.state import Session, StateError
from agent_guest.ticker import Ticker
from agent_guest.transcript import POLL_SECONDS, QUIET_STATES, TranscriptFollower

RUNNING_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle"})
# States in which a session's workspace may change; any other state ends its capture.
CAPTURE_STATES = RUNNING_STATES | {"sandbox_ready", "resuming"}
# QUIET_STATES (transcript.py): the workspace is reconciled once after the session entered one, then again only when
# the transcript grew (a turn between two wakes), the session works again or it ends (HOT-55: idle sessions cost the
# control process nothing). A background job the agent started may still write files meanwhile; they are reported at
# the next of these passes.
HINTS = "hints"
"""The key of the one hint job of the process on ``Capture.hints``."""
ATTACH = "attach"
"""The key (with the excluded session) of an attach job on ``Capture.scans`` (``Capture.attach_later``)."""
SCAN_SHARE = 10
"""A walk of the workspace takes at most one tenth of the time: after a walk that cost the scanner thread t seconds of
CPU the next pass waits at least ``SCAN_SHARE * t`` (a workspace of 100 000 files walks in seconds). CPU time, not
wall time: waiting for the scanner lock (an import) or for a busy CPU does not stretch the wait."""
MAX_PATH = 4096
RECORDING_FILES = ("terminal.cast",)
"""Files an older guest image recorded into a session directory (E-46); ``purge_recordings`` removes them."""
RECORDING_DIRS = ("/run/agent-guest/capture",)
"""Directories of the terminal recorder of an older guest image (its FIFOs); ``purge_recordings`` removes them."""


@dataclass(eq=False)
class SessionCapture:
    session: Session
    scanner: WorkspaceScanner
    follower: TranscriptFollower | None = None
    quiet: bool = False
    """The last pass was made while the session waited for a prompt (``QUIET_STATES``)."""
    seen: int = -1
    """``TranscriptFollower.lines_read`` at the last pass."""
    wait: float = RECONCILE_SECONDS


class WalkTurn:
    """One full walk of a workspace at a time in the control process (module docstring). ``turn(urgent=True)`` - a
    session's last pass or a baseline - goes before every reconciliation that waits; urgent turns among themselves
    come in the order the lock gives them. ``turn(abort=...)`` gives up waiting once ``abort()`` is true (checked
    whenever the turn changes hands and at ``wake``) and yields ``False`` without the turn."""

    def __init__(self) -> None:
        self._ready = threading.Condition()
        self._walking = False
        self._urgent = 0

    @contextmanager
    def turn(self, urgent: bool = False, abort: Callable[[], bool] = lambda: False) -> Iterator[bool]:
        def free() -> bool:
            return not self._walking and (urgent or not self._urgent)

        with self._ready:
            self._urgent += urgent
            try:
                self._ready.wait_for(lambda: abort() or free())
                # granted only on a free turn, decided once: an abort that turned false again never adds a walk
                granted = free() and not abort()
            finally:
                self._urgent -= urgent
            self._walking = self._walking or granted
        try:
            yield granted
        finally:
            if granted:
                with self._ready:
                    self._walking = False
                    self._ready.notify_all()

    def wake(self) -> None:
        """Let every waiting turn look at its ``abort`` again."""
        with self._ready:
            self._ready.notify_all()


def purge_recordings(sessions_root: str, directories: tuple[str, ...] = RECORDING_DIRS) -> int:
    """Delete the recordings an older guest image left (module docstring); returns the number of files and
    directories removed. Only regular files are unlinked (never a link a session could have planted), a missing
    root or entry is skipped."""
    removed = 0
    try:
        names = sorted(os.listdir(sessions_root))
    except OSError:
        names = []
    for name in names:
        for file_name in RECORDING_FILES:
            path = os.path.join(sessions_root, name, file_name)
            try:
                if stat.S_ISREG(os.lstat(path).st_mode):
                    os.unlink(path)
                    removed += 1
            except OSError:
                continue
    for directory in directories:
        if os.path.isdir(directory) and not os.path.islink(directory):
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed


def _relative(session: Session, paths: list[str]) -> list[str]:
    """File hints (absolute paths, lexically inside the workspace) as workspace-relative paths."""
    prefix = session.workspace.rstrip("/") + "/"
    return [path.removeprefix(prefix) for path in paths]


def _logged(what: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception:
        sys.stderr.write(f"agent-guest-control: {what} failed\n")
        traceback.print_exc(file=sys.stderr)


class Capture:
    """The captures of one control process."""

    def __init__(
        self,
        context: ControlContext,
        terminal: tmux.Tmux | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        scan_seconds: float = SCAN_SECONDS,
        reconcile_seconds: float = RECONCILE_SECONDS,
        poll: float = POLL_SECONDS,
        cpu_time: Callable[[], float] = time.thread_time,
    ) -> None:
        """``scan_seconds``: the tick of the hint job and the delay of the first pass after a start from an index;
        ``reconcile_seconds``: the interval of the reconciliation walk (module docstring)."""
        self.context = context
        self.terminal = terminal or tmux.Tmux()
        self.monotonic = monotonic
        self.cpu_time = cpu_time
        self.scan_seconds = scan_seconds
        self.reconcile_seconds = reconcile_seconds
        self.poll = poll
        self.sessions: dict[str, SessionCapture] = {}
        self._starting: dict[str, threading.Event] = {}
        """Sessions whose index a start (``ensure_scanner``), an import without capture (``_transient``) or a last pass
        (``agent_ended``) owns now; each event is set when its owner is done. Every owner registers only while no other
        one is registered, under ``_lock``."""
        self._ending: set[str] = set()
        """Sessions whose last pass runs (``agent_ended``)."""
        self.closed = False
        self._lock = threading.RLock()
        self.walks = WalkTurn()
        # one thread walks the workspaces of all sessions, one checks the file hints of all sessions, one follows all
        # transcripts (HOT-55): a walk of seconds never delays a hint or a transcript line, and no more threads than
        # these three compete with the hook decisions
        self.scans = Ticker("agent-guest-scanner", inotify=False)
        self.hints = Ticker("agent-guest-hints", inotify=False)
        self._hinting = False
        self._hinted = threading.Condition()
        self._hinting_capture: SessionCapture | None = None
        """The capture whose taken hints the hint job checks now (``_hint_pass``)."""
        self.follows = Ticker("agent-guest-transcript")

    def _session(self, session_id: str) -> Session:
        session = self.context.state.session(session_id)
        if session is None or session.state not in CAPTURE_STATES or session.uid < 0:
            raise StateError("not_found")
        return session

    @staticmethod
    def base(session: Session) -> str:
        return session.workspace.rpartition("/")[0]

    # -- lifecycle ----------------------------------------------------------------------------------------------

    def ensure_scanner(self, session_id: str) -> SessionCapture:
        """The session's capture; a new one starts its scanner outside ``_lock`` (a baseline waits for its turn among
        the walks, ``WalkTurn``), so the events and ops of other sessions never wait for a walk. Other callers for the
        same session wait for that start (``_starting``)."""
        while True:
            with self._lock:
                existing = self.sessions.get(session_id)
                if existing is not None:
                    return existing
                if self.closed:
                    raise StateError("not_found")  # the control process stops: nothing is attached any more
                pending = self._starting.get(session_id)
                if pending is None:
                    session = self._session(session_id)
                    self._starting[session_id] = threading.Event()
                    break
            pending.wait()
        try:
            scanner = WorkspaceScanner(self.context.journal, session_id, self.base(session), session.uid)
            return self._attach(session, scanner, scanner.start(walking=partial(self.walks.turn, urgent=True)))
        finally:
            with self._lock:
                self._starting.pop(session_id).set()

    def _attach(self, session: Session, scanner: WorkspaceScanner, indexed: bool) -> SessionCapture:
        """Register the started scanner's capture and its jobs (``ensure_scanner``); refused once the process stops."""
        with self._lock:
            if self.closed:
                raise StateError("not_found")
            capture = SessionCapture(session, scanner, wait=self.reconcile_seconds)
            self.sessions[session.id] = capture
            # From an index the tree may have changed meanwhile (a restart, a resume): a first pass soon reports it. A
            # new baseline is the tree itself: its first reconciliation is due after the interval.
            first = self.scan_seconds if indexed else self.reconcile_seconds
            self.scans.schedule(capture, partial(self._scan_pass, capture), delay=first)
            if not self._hinting:
                self._hinting = True
                self.hints.schedule(HINTS, self._hint_pass, delay=self.scan_seconds)
            return capture

    def import_guard(self, session: Session) -> files.Guard:
        """The ``guard`` of ``files.import_tar`` for ``session`` (module docstring); it surveys the staged tree at
        once, before the tree is moved."""

        def guard(directory: str, tree: int) -> AbstractContextManager[object]:
            try:
                running = self.ensure_scanner(session.id).scanner
            except StateError:
                transient = WorkspaceScanner(self.context.journal, session.id, self.base(session), session.uid)
                return self._transient(transient, directory, transient.survey(tree, directory))
            return running.materializing(directory, running.survey(tree, directory))

        return guard

    def change_guard(self, session: Session) -> files.ChangeGuard:
        """The ``guard`` of ``files.import_changes`` (HOT-52 stage 4): the written files become known, the deleted
        ones are forgotten, nothing is reported."""

        def guard(directory: str, tree: int, written: Sequence[str], deleted: Sequence[str]) -> Any:
            try:
                running = self.ensure_scanner(session.id).scanner
            except StateError:
                transient = WorkspaceScanner(self.context.journal, session.id, self.base(session), session.uid)
                survey = transient.survey_paths(tree, directory, written)
                return self._transient(transient, lambda scanner: scanner.changing(directory, survey, deleted, written))
            return running.changing(directory, running.survey_paths(tree, directory, written), deleted, written)

        return guard

    @contextmanager
    def _transient(
        self,
        scanner: WorkspaceScanner,
        directory: str | Callable[[WorkspaceScanner], AbstractContextManager[object]],
        survey: Survey | None = None,
    ) -> Iterator[None]:
        """The import into a session without capture owns the session's index like a start (``_starting``): a start
        of the capture waits for it, and it waits for a start in progress. `directory` is the imported directory
        (``materializing`` with `survey`) or, for an import of changes (HOT-52 stage 4), the function that gives the
        scanner's context of it (``changing``)."""

        def body(owner: WorkspaceScanner) -> AbstractContextManager[object]:
            if callable(directory):
                return directory(owner)
            return owner.materializing(directory, survey if survey is not None else Survey({}))

        session_id = scanner.session_id
        while True:
            with self._lock:
                # A capture attached meanwhile (the session started) owns the index: its scanner adopts the import.
                running = self.sessions.get(session_id)
                pending = self._starting.get(session_id)
                if running is None and pending is None:
                    self._starting[session_id] = threading.Event()
                if running is not None or pending is None:
                    break
            pending.wait()
        if running is not None:
            with body(running.scanner):
                yield
            return
        try:
            scanner.start(walking=partial(self.walks.turn, urgent=True))
            with body(scanner):
                yield
        finally:
            with self._lock:
                self._starting.pop(session_id).set()

    def sandbox_ready(self, session_id: str) -> None:
        self.ensure_scanner(session_id)

    def _scan_pass(self, capture: SessionCapture) -> float | None:
        """One wake of the session's reconciliation job on the scan worker (``scans``): a walk every
        ``reconcile_seconds`` while the agent can change files; while it waits (``QUIET_STATES``) one walk after the
        turn ended and none after it; a long walk stretches the wait so that walking takes at most ``1 / SCAN_SHARE``
        of the time (HOT-55). A turn that began and ended between two wakes is seen by the transcript it wrote
        (``TranscriptFollower.lines_read`` moved): the session is walked again although it looks idle. ``None`` once
        the session ended."""
        session = capture.session
        current = self.context.state.session(session.id)
        if current is None or current.state not in CAPTURE_STATES:
            # Ended without agent_ended (stopped before the start, or attached again after a restart).
            self.agent_ended(session.id)
            return None
        read = self._lines_read(session.id)
        if current.state in QUIET_STATES and capture.quiet and read == capture.seen:
            return capture.wait
        started = self.cpu_time()
        with self.walks.turn(abort=lambda: self.sessions.get(session.id) is not capture) as granted:
            if not granted:
                return None  # the session ended while the pass waited: its last pass walks (``agent_ended``)
            if capture.scanner.busy():
                # an import holds this scanner (``materializing``) for seconds: the worker walks the other sessions
                # meanwhile and comes back for this one
                return self.scan_seconds
            _logged("workspace scan", lambda: self.scan(session, capture.scanner))
        capture.quiet, capture.seen = current.state in QUIET_STATES, read
        capture.wait = max(self.reconcile_seconds, SCAN_SHARE * (self.cpu_time() - started))
        return capture.wait

    def _lines_read(self, session_id: str) -> int:
        """The transcript lines the session's follower has read so far (0 without a follower)."""
        follower: TranscriptFollower | None = getattr(self.sessions.get(session_id), "follower", None)
        return 0 if follower is None else follower.lines_read

    def _hint_pass(self) -> float:
        """One tick of the hint job (``hints``): the file hints of every session are checked now. A scanner that a walk
        or an import holds is not waited for, and a check that fails is logged: that session's hints stay queued for
        the next tick (or for its last pass, which waits for this check when the session ends meanwhile), and the other
        sessions are served all the same."""
        # ``dict.copy`` is one operation under the interpreter lock (like the lookup of ``running_capture``): no wait
        # for ``_lock``.
        for capture in self.sessions.copy().values():
            session = capture.session
            with self._hinted:
                if self.sessions.get(session.id) is not capture:
                    continue  # ended meanwhile: its last pass takes the hints
                self._hinting_capture = capture  # a last pass of the session waits for this check (``agent_ended``)
            try:
                paths = FILE_HINTS.take(session.id)
                checked = not paths
                try:
                    checked = checked or capture.scanner.check_hints(_relative(session, paths))
                except Exception:
                    sys.stderr.write("agent-guest-control: file hints failed\n")
                    traceback.print_exc(file=sys.stderr)
                if not checked:
                    FILE_HINTS.put_back(session.id, paths)  # the next tick or the session's last pass takes them
            finally:
                with self._hinted:
                    self._hinting_capture = None
                    self._hinted.notify_all()
        return self.scan_seconds

    def scan(self, session: Session, scanner: WorkspaceScanner) -> None:
        for rel in _relative(session, FILE_HINTS.take(session.id)):
            scanner.check(rel)
        scanner.scan()

    def agent_starting(self, session_id: str) -> None:
        capture = self.ensure_scanner(session_id)  # outside ``_lock``: a baseline may wait for a walk
        with self._lock:
            if self.sessions.get(session_id) is not capture:
                return  # ended meanwhile (``agent_ended``)
            self._stop_run(capture)
            if sessions.manager(self.context).agent_kind(session_id) != "claude":
                return
            session = self._session(session_id)
            journal, state = self.context.journal, self.context.state
            capture.follower = TranscriptFollower(
                journal,
                state,
                session_id,
                self.base(session),
                session.uid,
                monotonic=self.monotonic,
                poll=self.poll,
                ticker=self.follows,
            )
            capture.follower.start()

    def _stop_run(self, capture: SessionCapture) -> None:
        follower, capture.follower = capture.follower, None
        if follower is not None:
            _logged("transcript capture", follower.stop)

    def agent_ended(self, session_id: str) -> None:
        while True:
            with self._lock:
                if session_id in self._ending:
                    return  # its last pass runs (the session's own job noticed the end as well)
                pending = self._starting.get(session_id)
                if pending is None:
                    capture = self.sessions.pop(session_id, None)
                    if capture is None:
                        return
                    # The last pass owns the session's index like a start (``_starting``): a start or an import of
                    # the session meanwhile waits for it and then loads the index it wrote.
                    self._starting[session_id] = ending = threading.Event()
                    self._ending.add(session_id)
                    break
            pending.wait()  # a start of the session in progress: end the capture it attaches
        try:
            self.walks.wake()  # a reconciliation of the session that waits for its turn gives up (``_scan_pass``)
            self._stop_run(capture)
            with self._hinted:
                # A check of the session's hints that runs now ends first (it never waits for a walk): the hints it
                # took are checked or put back before the last pass takes them.
                self._hinted.wait_for(lambda: self._hinting_capture is not capture)
            # The last pass takes its turn before every waiting reconciliation (module docstring), then ends the
            # session's job: a pass of it that runs now ends without walking, as it cannot get the turn.
            with self.walks.turn(urgent=True):
                self.scans.cancel(capture)  # waits for that pass (not when the pass itself ends the session)
                _logged("workspace scan", lambda: self.scan(capture.session, capture.scanner))
        finally:
            with self._lock:
                del self._starting[session_id]  # nothing replaces it: every other owner waits for it first
                self._ending.discard(session_id)
            ending.set()

    def close(self) -> None:
        """Stop every capture of this process and wait for its passes (the control process stops); the follower
        writes what it read. A restarted process attaches again (``attach_running``)."""
        with self._lock:
            self.closed = True
            captures = list(self.sessions.values())
            self.sessions.clear()
        self.walks.wake()  # passes that wait for their turn give up
        for capture in captures:
            self.scans.cancel(capture)
            self._stop_run(capture)
        self.scans.close()
        self.hints.close()
        self.follows.close()

    def attach_running(self, exclude: str | None = None) -> None:
        """Attach the capture of running sessions that have none (after a restart of the control process); a session
        whose start is in progress is left to it."""
        if self.closed:
            return
        for session in self.context.state.sessions():
            with self._lock:
                attached = session.id in self.sessions or session.id in self._starting
            if attached or session.id == exclude or session.state not in RUNNING_STATES:
                continue
            if self.terminal.has_session(tmux.session_name(session.id)):
                _logged("capture attach", partial(self.agent_starting, session.id))

    def attach_later(self, exclude: str | None = None) -> None:
        """``attach_running`` as a job of the scan worker: the op or event that asks for it never waits for the
        baseline walk of another session. Requests with the same ``exclude`` before the job ran are one job."""
        self.scans.schedule((ATTACH, exclude), partial(self._attach_job, exclude))

    def _attach_job(self, exclude: str | None) -> None:
        self.attach_running(exclude)

    # -- op -------------------------------------------------------------------------------------------------------

    def file_written(self, session_id: str, path: str, op: str) -> bool:
        if self.context.state.session(session_id) is None:
            raise StateError("not_found")
        try:
            session = self._session(session_id)
        except StateError:
            return False  # the session is ending: its last scan reports the file
        given = path.strip(JS_WHITESPACE)
        absolute = lexical(given if given.startswith("/") else f"{session.workspace}/{given}")
        absolute = shown.disk_path(session.workspace, absolute)  # a restored session's program names another text
        prefix = session.workspace.rstrip("/") + "/"
        if not absolute.startswith(prefix):
            return False
        capture = self.ensure_scanner(session_id)
        return capture.scanner.check(absolute.removeprefix(prefix), op)


_CAPTURE = "_capture"
_capture_lock = threading.Lock()


def install(context: ControlContext, created: Capture) -> Capture:
    vars(context)[_CAPTURE] = created
    context.on_close(created.close)
    return created


def capture(context: ControlContext) -> Capture:
    """The capture of this control process; the tmux client of the session manager is shared."""
    with _capture_lock:
        existing = vars(context).get(_CAPTURE)
        if isinstance(existing, Capture):
            return existing
        reconcile = float(context.config.reconcile_seconds)
        return install(context, Capture(context, sessions.manager(context).tmux, reconcile_seconds=reconcile))


def running_capture(context: ControlContext, session_id: str) -> SessionCapture | None:
    """The capture of ``session_id`` if this control process has one (never creates the capture). It does not wait for
    ``Capture._lock`` (``GET /v1/metrics`` has 2 s): one lookup in the dict is atomic."""
    existing = vars(context).get(_CAPTURE)
    if not isinstance(existing, Capture):
        return None
    return existing.sessions.get(session_id)


def _event(handler: Callable[[Capture, str], None]) -> Callable[[ControlContext, str], None]:
    def callback(context: ControlContext, session_id: str) -> None:
        current = capture(context)
        if current.closed:
            return  # a session event while the control process stops (its watchers end first)
        handler(current, session_id)
        current.attach_later(exclude=session_id)

    return callback


def file_written(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    path, op = args.get("path"), args.get("op")
    if (
        set(args) != {"session_id", "path", "op"}
        or not isinstance(args["session_id"], str)
        or not isinstance(path, str)
        or not path
        or "\x00" in path
        or len(path) > MAX_PATH
        or op not in ("write", "edit")
    ):
        raise StateError("request_invalid")
    current = capture(context)
    current.attach_later()
    return {"reported": current.file_written(args["session_id"], path, op)}


def startup(context: ControlContext) -> None:
    removed = purge_recordings(sessions.paths_of(context).sessions_root)
    if removed:
        sys.stderr.write(f"agent-guest-control: removed {removed} terminal recording(s) of an older image (E-46)\n")
    if any(session.state in RUNNING_STATES for session in context.state.sessions()):
        capture(context).attach_running()


STARTUP = startup
SESSION_EVENTS = {
    "sandbox_ready": _event(Capture.sandbox_ready),
    "agent_starting": _event(Capture.agent_starting),
    "agent_ended": _event(Capture.agent_ended),
}
API_OPS = {"capture.file_written": file_written}
