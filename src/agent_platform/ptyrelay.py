"""The person's `ssh` in a pseudo terminal of the window (KONZEPT E-56, ADR-544 section "Files into the window").

Without files into the window, `ssh` runs on the person's terminal itself. To look at the keys on their way
(`agent_platform.windowfiles.Filter`), the window starts `ssh` on a pseudo terminal of its own instead and passes the
bytes between the two, as `script` or `tmux` do:

- this terminal goes into raw mode once `ssh` put its own terminal (the pseudo terminal) into raw mode, as `ssh` does
  when the session is up (`_follow`), and back when it ended; before that Ctrl-C interrupts the window as without
  files (the pseudo terminal is nobody's controlling terminal, so only this terminal can make the signal);
- what `ssh` writes goes to this terminal unchanged (`_out`); what the person types goes through `feed` to `ssh`
  (`_in`), in its order: while `feed` uploads a file, the keys typed meanwhile wait; should `feed` fail unexpectedly,
  the keys go on as typed;
- a change of this terminal's size goes to the pseudo terminal and `ssh` is told (`SIGWINCH`), so tmux in the VM
  follows it as before;
- `say` writes one plain line of the window on the terminal's last row, cut to its width in columns (`fit`: wide
  characters take two), the cursor kept where it was (tmux draws that row again with its next update).

Nothing is stored, logged or sent anywhere but to `ssh` and to this terminal (KONZEPT E-46).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import termios
import threading
import tty
import unicodedata
from collections.abc import Callable, Sequence
from typing import Any

READ_BYTES = 65536
KEY_BYTES = 4096
JOIN_SECONDS = 2.0
MODE_POLL_S = 0.05
"""How often the key thread looks whether `ssh` put the pseudo terminal into raw mode yet (`Relay._follow`)."""
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def fit(text: str, columns: int) -> str:
    """The start of `text` that takes at most `columns` columns of a terminal: a wide character (CJK, most emoji)
    takes two, a combining mark none."""
    used = 0
    for index, char in enumerate(text):
        if unicodedata.combining(char):
            continue
        used += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if used > columns:
            return text[:index]
    return text


def size_of(fd: int) -> bytes | None:
    """The window size of the terminal `fd` (`TIOCGWINSZ`), None for a file that is no terminal."""
    try:
        return fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
    except OSError:
        return None


class Relay:
    """`ssh` (`argv`) on a pseudo terminal, joined with this terminal (`stdin`, `stdout`) through `feed` (module
    docstring). Behaves like the `subprocess.Popen` of `ssh` for the window: `wait`, `terminate`."""

    def __init__(
        self,
        argv: Sequence[str],
        feed: Callable[[bytes], bytes],
        *,
        stdin: int = 0,
        stdout: int = 1,
        popen: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self.feed, self.stdin, self.stdout = feed, stdin, stdout
        self.master, slave = pty.openpty()
        size = size_of(stdin)
        if size is not None:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
        try:
            self.process = popen(list(argv), stdin=slave, stdout=slave, stderr=slave)
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        self.saved = termios.tcgetattr(stdin) if os.isatty(stdin) else None
        self.raw = False
        """This terminal is in raw mode (`_follow`)."""
        self.lock = threading.Lock()
        self.ended = False
        self.wake_read, self.wake_write = os.pipe()
        self.previous: Any = None
        if threading.current_thread() is threading.main_thread():
            self.previous = signal.signal(signal.SIGWINCH, self.resized)
        self.threads = [threading.Thread(target=self._out, daemon=True), threading.Thread(target=self._in, daemon=True)]
        for thread in self.threads:
            thread.start()

    # --- the two directions ---

    def _out(self) -> None:
        """What `ssh` writes, to this terminal, until the pseudo terminal ends (EIO once `ssh` closed its side)."""
        while data := _read(self.master, READ_BYTES):
            self._write(data)

    def _in(self) -> None:
        """What the person types, through `feed` to `ssh`, until the window ends or this terminal closes."""
        while True:
            self._follow()
            wait = None if self.raw or self.saved is None else MODE_POLL_S
            ready, _, _ = select.select([self.stdin, self.wake_read], [], [], wait)
            if self.wake_read in ready:
                return
            if not ready:
                continue
            data = _read(self.stdin, KEY_BYTES)
            if not data:
                return
            try:
                out = self.feed(data)
            except Exception:
                out = data  # the filter failed unexpectedly: the keys go on as typed, never lost or held
            if self.ended:
                return  # the window ended while a file was put into the session: nothing goes to a closed `ssh`
            try:
                _write_all(self.master, out)
            except OSError:
                return

    def _follow(self) -> None:
        """This terminal goes raw once `ssh` put the pseudo terminal into raw mode (module docstring)."""
        if self.raw or self.saved is None:
            return
        with contextlib.suppress(termios.error):
            if not termios.tcgetattr(self.master)[3] & termios.ICANON:
                tty.setraw(self.stdin, termios.TCSANOW)  # at once, and without dropping keys typed ahead
                self.raw = True

    def _write(self, data: bytes) -> None:
        with self.lock, contextlib.suppress(OSError):
            _write_all(self.stdout, data)

    def say(self, line: str) -> None:
        """One plain line of the window on the terminal's last row, cut to its width (module docstring); nothing after
        the end."""
        if self.ended:
            return
        text = _CONTROL.sub("", line)
        size = size_of(self.stdout)
        rows, cols = struct.unpack("HHHH", size)[:2] if size is not None else (0, 0)
        if rows < 1 or cols < 2:
            self._write(f"{text}\r\n".encode())
            return
        self._write(f"\x1b7\x1b[{rows};1H\x1b[2K{fit(text, cols - 1)}\x1b8".encode())

    def resized(self, _signum: int = signal.SIGWINCH, _frame: object = None) -> None:
        """This terminal changed its size: the pseudo terminal takes it and `ssh` is told."""
        size = size_of(self.stdin)
        if size is None or self.ended:
            return
        with contextlib.suppress(OSError):
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)
        with contextlib.suppress(ProcessLookupError, AttributeError):
            os.kill(self.process.pid, signal.SIGWINCH)

    # --- the process ---

    def wait(self, timeout: float | None = None) -> int:
        """`ssh`'s exit status once it ended (`subprocess.TimeoutExpired` while it runs after `timeout`); then the
        terminal is as it was before."""
        status = int(self.process.wait(timeout=timeout))
        self.close()
        return status

    def terminate(self) -> None:
        self.process.terminate()

    def close(self) -> None:
        """End both directions and give this terminal back (once)."""
        if self.ended:
            return
        self.ended = True
        os.write(self.wake_write, b"x")
        for thread in self.threads:
            thread.join(JOIN_SECONDS)
        if self.saved is not None:
            with contextlib.suppress(termios.error):
                termios.tcsetattr(self.stdin, termios.TCSADRAIN, self.saved)
        if self.previous is not None:
            signal.signal(signal.SIGWINCH, self.previous)
        for fd in (self.master, self.wake_read, self.wake_write):
            with contextlib.suppress(OSError):
                os.close(fd)


def _read(fd: int, most: int) -> bytes:
    """What `fd` holds now; b"" at its end or for an error (a pseudo terminal whose other side closed answers EIO)."""
    try:
        return os.read(fd, most)
    except OSError:
        return b""


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
