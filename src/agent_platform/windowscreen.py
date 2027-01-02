"""`window screen`: the terminal of a session as text, for a caller that has no terminal (ADR-4749 D8, ADR-5431
section 7; KONZEPT E-56, ADR-544).

A person sees and types into the tmux pane of a session with `window open`, which needs a terminal. An agent has none,
so this command is the same connection without one: the device request `terminal.attach`, the hub's tunnel and the
person's own `ssh` (`agent_platform.terminal.attach`), with `ssh` on a pseudo terminal this command owns instead of on a
terminal of the computer. Whoever may read the task reads the screen; only who may write it types (a reader's tmux
client takes no keys, `agent_guest.attach`). The hub and the device decide that as for every window: this command adds
no right and no way around one.

One call is one connection:

1. `ssh` starts on a pseudo terminal of `--rows` x `--cols` (`Capture`); tmux draws the pane into it.
2. Once the screen stood still for `SETTLE_S`, the keys are typed, when the call names some: the text of `--type` (`-`
   reads it from standard input), then the keys of `--key` in their order (`KEYS`). A pane that keeps drawing gets
   them after `KEYS_LATEST_S`, or after half of `--seconds` when that is sooner, so a key such as `escape` or `ctrl-c`
   reaches a program that never stands still.
3. Once the screen stood still again, or after `--seconds` at the latest, whatever the pane draws, the client
   detaches (`Ctrl-b d`) and the connection ends; an `ssh` that is still there `END_S` later is ended.
4. The answer holds the screen as the pane showed it when the client left: `screen`, one string per row, trailing
   blanks cut (`Screen`, a renderer of the control sequences tmux writes to `xterm-256color`; colours and attributes
   are dropped). What the leaving client writes after the detach is no part of it.

A suspended or resuming session is attached to as `window open` does: the device wakes it for the connection.

Nothing of the screen is stored, logged or sent anywhere: it exists in this process until the answer is printed on
standard output, which the caller asked for (KONZEPT E-46). The text to type is an argument or standard input of this
call and goes nowhere but into `ssh`.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import fcntl
import os
import pty
import select
import struct
import subprocess
import termios
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from agent_platform import sessions, tasks, terminal
from agent_platform.account import Account
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.devicereq import device_keys
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import is_uuid7, uuid7

ROWS, COLS = 50, 160
ROWS_RANGE, COLS_RANGE = (5, 200), (20, 400)
SECONDS, SECONDS_RANGE = 20, (2, 120)
SETTLE_S = 1.0
"""How long the screen must stand still before the keys are typed or the client detaches."""
KEYS_LATEST_S = 5.0
"""A pane that never stands still gets the keys after this long, or after half of `--seconds` when that is sooner."""
END_S = 3.0
"""How long `ssh` may take to end after the detach before it is ended."""
TYPE_MAX = 4096
DETACH = b"\x02d"
"""`Ctrl-b d`: the one way a client leaves (`agent_guest.attach.KEY_TABLES`); a reader's client takes it as well."""
KEYS: dict[str, bytes] = {
    "enter": b"\r",
    "escape": b"\x1b",
    "tab": b"\t",
    "backspace": b"\x7f",
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "ctrl-c": b"\x03",
    "ctrl-o": b"\x0f",
}
"""The keys `--key` names, as a terminal sends them."""
PANE_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming"})
"""Session states the command attaches in, those of `window open` (`agent_platform.window.PANE_STATES`): the pane is
there, or the device wakes a paused session for it."""
OUTCOMES = {0: "attached", terminal.GONE: "gone", terminal.FAILED: "failed"}
RELATIVE: dict[str, tuple[int, int]] = {"A": (-1, 0), "B": (1, 0), "e": (1, 0), "C": (0, 1), "a": (0, 1), "D": (0, -1)}
"""The control sequences that move the cursor by a count: rows down and columns right per step."""


class Screen:
    """What a terminal of `rows` x `cols` shows after the bytes fed to it (module docstring, 4)."""

    def __init__(self, rows: int, cols: int) -> None:
        self.rows, self.cols = rows, cols
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.pending = ""
        """The start of a control sequence whose end has not come yet."""
        self._reset()

    def _reset(self) -> None:
        self.cells = [[" "] * self.cols for _ in range(self.rows)]
        self.row = self.col = 0
        self.top, self.bottom = 0, self.rows - 1
        self.saved = (0, 0)

    def lines(self) -> list[str]:
        return ["".join(row).rstrip() for row in self.cells]

    def feed(self, data: bytes) -> None:
        text = self.pending + self.decoder.decode(data)
        self.pending = ""
        at = 0
        while at < len(text):
            char = text[at]
            if char != "\x1b":
                self._plain(char)
                at += 1
                continue
            end = self._sequence(text, at)
            if end is None:
                self.pending = text[at:]
                return
            at = end

    # --- text and the one-byte controls ---

    def _plain(self, char: str) -> None:
        if char == "\r":
            self.col = 0
        elif char in "\n\x0b\x0c":
            self._index()
        elif char == "\b":
            self.col = max(0, self.col - 1)
        elif char == "\t":
            self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)
        elif char >= " " and char != "\x7f":
            self._put(char)

    def _put(self, char: str) -> None:
        if unicodedata.combining(char):
            return
        wide = unicodedata.east_asian_width(char) in ("W", "F")
        if self.col + (2 if wide else 1) > self.cols:
            self.col = 0
            self._index()
        self.cells[self.row][self.col] = char
        self.col += 1
        if wide and self.col < self.cols:
            self.cells[self.row][self.col] = ""
            self.col += 1

    def _index(self) -> None:
        """One row down; at the bottom of the scrolling region its rows move up."""
        if self.row == self.bottom:
            self._scroll(self.top, 1)
        elif self.row < self.rows - 1:
            self.row += 1

    def _reverse(self) -> None:
        if self.row == self.top:
            self._scroll(self.top, -1)
        elif self.row > 0:
            self.row -= 1

    def _scroll(self, first: int, count: int) -> None:
        """Rows `first` to the bottom of the region move up by `count` (down for a negative one); blank rows follow."""
        if not self.top <= first <= self.bottom:
            return
        region = self.cells[first : self.bottom + 1]
        moved = min(abs(count), len(region))
        blank = [[" "] * self.cols for _ in range(moved)]
        region = region[moved:] + blank if count > 0 else blank + region[: len(region) - moved]
        self.cells[first : self.bottom + 1] = region

    # --- control sequences ---

    def _sequence(self, text: str, at: int) -> int | None:
        """The index after the sequence that starts at `at` (an ESC), None while its end has not come."""
        if at + 1 >= len(text):
            return None
        kind = text[at + 1]
        if kind == "[":
            return self._control(text, at + 2)
        if kind in "]P_^X":  # a string for the terminal (title, clipboard, ...): dropped up to its end
            return self._string(text, at + 2, bell=kind == "]")
        if kind in "()*+#%":  # a character set: one more byte
            return at + 3 if at + 2 < len(text) else None
        self._escape(kind)
        return at + 2

    def _control(self, text: str, start: int) -> int | None:
        end = start
        while end < len(text) and not "@" <= text[end] <= "~":
            end += 1
        if end >= len(text):
            return None
        self._csi(text[start:end], text[end])
        return end + 1

    @staticmethod
    def _string(text: str, start: int, *, bell: bool) -> int | None:
        ends = [(text.find("\x1b\\", start), 2), *([(text.find("\x07", start), 1)] if bell else [])]
        found = [(end, size) for end, size in ends if end >= 0]
        if not found:
            return None
        end, size = min(found)
        return end + size

    def _escape(self, kind: str) -> None:
        if kind == "7":
            self.saved = (self.row, self.col)
        elif kind == "8":
            self.row, self.col = self.saved
        elif kind == "M":
            self._reverse()
        elif kind == "D":
            self._index()
        elif kind == "E":
            self.col = 0
            self._index()
        elif kind == "c":
            self._reset()

    def _csi(self, params: str, final: str) -> None:
        numbers = [int(part) if part.isdigit() else 0 for part in params.lstrip("?>=<").split(";")]
        first, second = numbers[0], numbers[1] if len(numbers) > 1 else 0
        count = max(1, first)
        if params[:1] in ("?", ">", "=", "<"):
            if final in "hl" and params[:1] == "?" and {1047, 1049} & set(numbers):
                self._erase_rows(0, self.rows)  # the alternate screen starts, and ends, empty
        elif final in RELATIVE:
            down, right = RELATIVE[final]
            self._move(self.row + down * count, self.col + right * count)
        elif final in "EF":
            self._move(self.row + (count if final == "E" else -count), 0)
        elif final in "Hf":
            self._move((first or 1) - 1, (second or 1) - 1)
        elif final in "G`":
            self._move(self.row, count - 1)
        elif final == "d":
            self._move(count - 1, self.col)
        else:
            self._edit(final, first, second)

    def _edit(self, final: str, first: int, second: int) -> None:
        count, inside = max(1, first), self.top <= self.row <= self.bottom
        if final == "J":
            self._erase_display(first)
        elif final == "K":
            self._erase_line(first)
        elif final in "LM" and inside:
            self._scroll(self.row, count if final == "M" else -count)
        elif final in "ST":
            self._scroll(self.top, count if final == "S" else -count)
        elif final in "P@X":
            self._chars(final, count)
        elif final == "r":
            top, bottom = (first or 1) - 1, (second or self.rows) - 1
            if 0 <= top < bottom < self.rows:
                self.top, self.bottom = top, bottom
                self.row = self.col = 0
        elif final == "s":
            self.saved = (self.row, self.col)
        elif final == "u":
            self.row, self.col = self.saved

    def _move(self, row: int, col: int) -> None:
        self.row, self.col = min(max(row, 0), self.rows - 1), min(max(col, 0), self.cols - 1)

    def _erase_rows(self, first: int, end: int) -> None:
        for row in range(first, end):
            self.cells[row] = [" "] * self.cols

    def _erase_display(self, mode: int) -> None:
        if mode == 0:
            self._erase_line(0)
            self._erase_rows(self.row + 1, self.rows)
        elif mode == 1:
            self._erase_line(1)
            self._erase_rows(0, self.row)
        else:
            self._erase_rows(0, self.rows)

    def _erase_line(self, mode: int) -> None:
        first, end = {0: (self.col, self.cols), 1: (0, self.col + 1)}.get(mode, (0, self.cols))
        self.cells[self.row][first:end] = [" "] * (end - first)

    def _chars(self, final: str, count: int) -> None:
        line, count = self.cells[self.row], min(count, self.cols - self.col)
        if final == "P":
            line[self.col :] = line[self.col + count :] + [" "] * count
        elif final == "@":
            line[self.col :] = ([" "] * count + line[self.col :])[: self.cols - self.col]
        else:
            line[self.col : self.col + count] = [" "] * count


class Capture:
    """`ssh` (`argv`) on a pseudo terminal of this command (module docstring, 1 to 3). Behaves like the
    `subprocess.Popen` of `ssh` for `terminal.attach`: `wait`, `terminate`."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        screen: Screen,
        keys: bytes = b"",
        seconds: float = SECONDS,
        settle: float = SETTLE_S,
        popen: Callable[..., Any] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.screen, self.keys, self.seconds, self.settle, self.clock = screen, keys, seconds, settle, clock
        self.typed = False
        """The keys went to `ssh` (whether the pane took them is the access the hub named)."""
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", screen.rows, screen.cols, 0, 0))
        try:
            self.process = popen(list(argv), stdin=slave, stdout=slave, stderr=slave)
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        """Read what `ssh` draws; type once the screen stands still, then detach (module docstring, 2 and 3)."""
        started = last = self.clock()
        drawn = detached = False
        left = 0.0
        keys_by = max(self.settle, min(self.seconds / 2, KEYS_LATEST_S))
        while True:
            try:
                ready, _, _ = select.select([self.master], [], [], 0.05)
            except (OSError, ValueError):
                return
            now = self.clock()
            if ready:
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    return
                if not data:
                    return
                if not detached:  # what comes after the detach is the client leaving, not the pane
                    self.screen.feed(data)
                    drawn, last = True, now
            # the bounds below count by the clock alone: a pane that never stops drawing meets them as a still one does
            if detached:
                if now - left >= END_S:  # `ssh` outlived the detach: it is ended, and the screen stays as it was
                    with contextlib.suppress(OSError):
                        self.process.terminate()
                    return
                continue
            late = now - started >= self.seconds
            still = drawn and now - last >= self.settle
            if self.keys and not self.typed and not late:
                if still or (drawn and now - started >= keys_by):
                    self._write(self.keys)
                    self.typed, last = True, now
                continue
            if still or late:
                self._write(DETACH)
                detached, left = True, now

    def _write(self, data: bytes) -> None:
        with contextlib.suppress(OSError):
            view = memoryview(data)
            while view:
                view = view[os.write(self.master, view) :]

    def wait(self, timeout: float | None = None) -> int:
        """`ssh`'s exit status once it ended (`subprocess.TimeoutExpired` while it runs after `timeout`); the screen
        is complete then."""
        status = int(self.process.wait(timeout=timeout))
        self.thread.join(2.0)
        with contextlib.suppress(OSError):
            os.close(self.master)
        return status

    def terminate(self) -> None:
        self.process.terminate()


def keys_of(text: str | None, names: Sequence[str]) -> bytes:
    """What the call types: the text as a keyboard sends it (a line break is Enter), then the named keys;
    `invalid_argument` for a text that is too long or holds a control character, which only `--key` sends."""
    typed = text or ""
    if len(typed) > TYPE_MAX:
        raise PlatformError("invalid_argument", reason="type_too_long")
    if any(unicodedata.category(char) == "Cc" and char not in "\n\t" for char in typed):
        raise PlatformError("invalid_argument", reason="type_control_character")
    return typed.replace("\n", "\r").encode() + b"".join(KEYS[name] for name in names)


def window_screen(
    account: Account,
    task: str,
    *,
    session: str | None = None,
    keys: bytes = b"",
    rows: int = ROWS,
    cols: int = COLS,
    seconds: int = SECONDS,
    ssh: str | None = terminal.SSH,
    attach: Callable[..., terminal.Attached] = terminal.attach,
    capture: Callable[..., Any] = Capture,
) -> dict[str, Any]:
    """One look at the pane of the task's main session, or of its session `session`, and the keys typed into it
    (module docstring). `opened` says what happened: `attached` with the `screen`, `waiting` while the session has
    neither a pane nor a pause the device ends for the connection (its `state`),
    `ended`, `outdated` for a device without the terminal, `gone` or `failed` as the forced command
    answers, `lost` with `why` when the connection broke."""
    if not is_uuid7(task) or (session is not None and not is_uuid7(session)):
        raise PlatformError("invalid_argument")
    if ssh is None:
        raise PlatformError("ssh_missing")
    answer = tasks.task_answer(account, task)
    main = tasks.main_session(answer)
    if session is not None:
        main = sessions.session_row(account, session)["session"]  # one of the task's sessions, else refused
        if main.get("task_id") != task:
            raise PlatformError("invalid_argument", reason="session_not_in_task")
    found: dict[str, Any] = {"task_id": task, "session_id": None if main is None else main.get("session_id")}
    if main is not None and main.get("running") is False:
        return {**found, "opened": "ended"}
    device = None if main is None else main.get("device_id")
    if main is None or main.get("state") not in PANE_STATES or not isinstance(device, str):
        return {**found, "opened": "waiting", "state": None if main is None else main.get("state")}
    if terminal.FEATURE not in terminal.device_features(account, device):
        return {**found, "opened": "outdated"}
    device_key = device_keys(account, device)
    if device_key is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    screen = Screen(rows, cols)
    shown: list[Any] = []

    def start(argv: Sequence[str]) -> Any:
        shown.append(capture(argv, screen=screen, keys=keys, seconds=seconds))
        return shown[0]

    connection = attach(account, str(main["session_id"]), uuid7(), (device, device_key), ssh=ssh, start=start)
    access = connection.local.access
    result = {**found, "access": access, "rows": rows, "cols": cols}
    if connection.status is None:
        return {**result, "opened": "lost", "why": connection.local.reason}
    opened = OUTCOMES.get(connection.status)
    if opened != "attached":
        return {**result, "opened": opened or "lost", **({} if opened else {"why": connection.local.reason})}
    typed = bool(keys) and bool(shown) and bool(shown[0].typed) and access == "write"
    return {**result, "opened": "attached", "typed": typed, "screen": screen.lines()}


def _bounded(name: str, low: int, high: int, value: str) -> int:
    if not value.isdigit() or not low <= int(value) <= high:
        raise argparse.ArgumentTypeError(f"{name} is a number from {low} to {high}")
    return int(value)


def _screen(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    text = None if args.type is None else text_argument(args, context, "type")
    return window_screen(
        account,
        args.task,
        session=args.session,
        keys=keys_of(text, args.key or []),
        rows=args.rows,
        cols=args.cols,
        seconds=args.seconds,
    )


def register(tree: Tree, group: Any, words: str) -> None:
    sub = tree.command(
        group,
        "screen",
        _screen,
        "the terminal of a task's session as text, without a terminal: what its pane shows, and keys typed into it",
        writes=True,
        example="agent-platform window screen <task_id> --session <session_id>",
        words="bildschirm screen terminal pane lesen tippen type keys ohne without tty " + words,
        then="agent-platform window screen <task_id> --type - --key enter",
    )
    sub.add_argument("task", help="the task ID")
    sub.add_argument("--session", help="a session of the task, also a subagent's (default: the task's main session)")
    sub.add_argument("--type", help="text to type into the pane once it is drawn (- reads it from stdin)")
    sub.add_argument("--key", action="append", choices=sorted(KEYS), help="a key to press after the text (repeatable)")
    sub.add_argument("--rows", type=partial(_bounded, "--rows", *ROWS_RANGE), default=ROWS, help="rows of the screen")
    sub.add_argument("--cols", type=partial(_bounded, "--cols", *COLS_RANGE), default=COLS, help="columns of it")
    sub.add_argument(
        "--seconds",
        type=partial(_bounded, "--seconds", *SECONDS_RANGE),
        default=SECONDS,
        help="the longest the connection lasts before it detaches",
    )
