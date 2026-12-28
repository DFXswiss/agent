"""The terminal pane of a session of the second agent program (ADR-544 section "Both agent programs"); standard library
only.

``SessionTerminal`` gives such a session what the first program's has by itself: the tmux session ``s-<id>`` from its
start to its end, which a person opens with the same command (``agent_guest.attach``). The pane runs ``tmux.py attend``:
the program's own terminal client starts when a person looks at it, in a unit of its own (``unit.terminal_command``),
and reaches the conversation over the session's socket (``codex_terminal.Endpoint``).

The session's worker owns one ``SessionTerminal`` per launch: ``open_pane`` with the launch, ``serve`` once the program
runs its conversation, ``follow`` when a person began a new one, ``close`` with the worker. A pane that cannot be opened
never ends the session: the work goes on, and attaching says that there is no terminal. A socket or a launch file that
could not be made is tried again with the looks at the pane (``ready``), which else would wait for it without end.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_guest import tmux
from agent_guest.codex_stdio import CodexStdioSession
from agent_guest.codex_terminal import Endpoint, Tap, Typed
from agent_guest.sandbox import unit

CONFIG = (
    "check_for_update_on_startup = false\n"
    "project_doc_max_bytes = 0\n"
    "\n"
    "[history]\n"
    'persistence = "none"\n'
    "\n"
    "[tui]\n"
    "screen_reader_detection_done = true\n"
)
"""The client's own configuration: how it draws, no provider and no tool. What the session may do is the app server's
configuration (``codex_runtime.config_text``); the client keeps no history of what a person typed."""


@dataclass(eq=False)
class SessionTerminal:
    """The pane, the client's files and the socket of one launch (module docstring)."""

    session_id: str
    base: str
    """The session's directory (root's)."""
    uid: int
    spec: unit.SessionSpec
    server: tmux.Tmux
    launch_dir: str
    sockets: str
    """The root-owned directory of every session's terminal socket (``unit.TERMINAL_SOCKETS``)."""
    helper: tuple[str, str]
    """The interpreter and ``tmux.py`` the pane runs."""
    chown: Callable[[str, int], None]
    queue: Callable[[Typed], bool]
    """Hand what a person asked for to the session's worker."""
    protocol: CodexStdioSession | None = field(default=None, init=False)
    status_file: str = field(default="", init=False)
    _tap: Tap | None = field(default=None, init=False)
    """The program's output once it runs its conversation (``serve``); None before."""
    _thread: str = field(default="", init=False)
    """The conversation the terminal is to show."""
    _shown: str = field(default="", init=False)
    """The conversation of the launch file; empty while there is none."""
    _failing: bool = field(default=False, init=False)
    """The last setup failed and was reported."""
    _endpoint: Endpoint | None = field(default=None, init=False)
    _closed: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    @property
    def name(self) -> str:
        return tmux.session_name(self.session_id)

    @property
    def launch_file(self) -> str:
        return f"{self.launch_dir}/{self.session_id}.terminal.json"

    def open_pane(self) -> bool:
        """The pane, waiting for a person; False when tmux refused it or the terminal is closed."""
        with self._lock:
            if self._closed:
                return False
            if not self.status_file:
                self.status_file = f"{self.launch_dir}/{self.session_id}.{secrets.token_hex(4)}.status"
            python, helper = self.helper
            try:
                self.server.new_session(self.name, [python, "-I", helper, "attend", self.name, self.launch_file])
            except (tmux.TmuxError, OSError, subprocess.SubprocessError):
                sys.stderr.write("agent-guest-control: terminal of a session not opened\n")
                return False
            return True

    def serve(self, protocol: CodexStdioSession, tap: Tap, thread_id: str) -> bool:
        """Take terminal clients for the conversation ``thread_id``; False when that is not possible now (``ready``
        tries it again)."""
        with self._lock:
            if self._closed:
                return False
            self.protocol, self._tap, self._thread = protocol, tap, thread_id
            return self._set_up(tap)

    def follow(self, thread_id: str) -> None:
        """A person began the conversation ``thread_id``: a client that starts from now on shows that one."""
        with self._lock:
            if self._closed or self._tap is None:
                return
            self._thread = thread_id
            self._set_up(self._tap)

    def ready(self) -> bool:
        """Whether a client can start as soon as the program runs its conversation; what failed before (a full disk, a
        directory that is not there) is tried again. False when it fails again."""
        with self._lock:
            return self._closed or self._tap is None or self._set_up(self._tap)

    def _set_up(self, tap: Tap) -> bool:
        """What is missing of the socket and the launch file; nothing of a step that fails stays behind."""
        try:
            if self._endpoint is None:
                self._files()
                path = f"{self.sockets}/{self.session_id}/{unit.TERMINAL_SOCKET}"
                endpoint = Endpoint(path, self.uid, tap, self, chown=self.chown)
                endpoint.open()
                self._endpoint = endpoint
            if self._shown != self._thread:
                tmux.write_launch(self.launch_file, unit.terminal_command(self.spec, self._thread), self.status_file)
                self._shown = self._thread
        except (OSError, unit.UnitError) as error:
            if not self._failing:
                sys.stderr.write("agent-guest-control: terminal of a session not served\n")
            self._failing = True
            if isinstance(error, unit.UnitError) and self._shown:
                self._thread = self._shown  # no conversation a client could show: the last one stays
            return False
        self._failing = False
        return True

    def left(self) -> bool:
        """Whether the client ended with status 0: the person left it, which ends the session as in the first program's
        pane, or systemd stopped it with the session's unit. Which of both the caller tells by that unit."""
        return tmux.read_status(self.status_file) == 0

    def close(self) -> None:
        """End the socket and the pane; the client's unit ends with the session's (``BindsTo``)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            endpoint, self._endpoint = self._endpoint, None
        if endpoint is not None:
            endpoint.close()
        with contextlib.suppress(tmux.TmuxError, OSError, subprocess.SubprocessError):
            self.server.kill_session(self.name)
        for path in (self.launch_file, self.status_file):
            if path:
                with contextlib.suppress(OSError):
                    os.unlink(path)
        with contextlib.suppress(OSError):
            os.rmdir(f"{self.sockets}/{self.session_id}")

    def _files(self) -> None:
        """The client's state directory, the session account's, with root's configuration mounted read-only over a
        placeholder; made here so a session that was paused before it had one gets it as well."""
        source, home = f"{self.base}/{unit.TERMINAL_CONFIG_SOURCE}", f"{self.base}/{unit.TERMINAL_DIR}"
        temporary = f"{source}.new"
        Path(temporary).write_text(CONFIG, encoding="utf-8")
        os.chmod(temporary, 0o444)
        os.replace(temporary, source)
        if not os.path.lexists(home):
            try:
                os.mkdir(home, 0o700)
                target = f"{home}/{unit.CODEX_CONFIG_TARGET}"
                Path(target).touch(mode=0o444)
                self.chown(home, self.uid)
            except OSError:
                shutil.rmtree(home, ignore_errors=True)  # the next attempt would take a half-made one as it is
                raise

    # -- the session's side of the socket (``codex_terminal.Handler``) --------------------------------------------

    def submit(self, typed: Typed) -> bool:
        return self.queue(typed)

    def interrupt(self) -> bool:
        return self.protocol is not None and self.protocol.interrupt().failure is None

    def opened(self) -> Mapping[str, Any] | None:
        return None if self.protocol is None else self.protocol.opened

    def initialized(self) -> Mapping[str, Any] | None:
        return None if self.protocol is None else self.protocol.initialized

    def recorded(self) -> bool:
        return self.protocol is not None and self.protocol.recorded
