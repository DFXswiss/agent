"""Excerpts of a GitHub Actions job log around its failures (`github.get_job_logs`, ADR-552; 03-api.md section 9).

A job log is plain text, one line per output line of a step, each with GitHub's time prefix (`2026-12-04T10:00:00.
1234567Z `). A failed job's log can be megabytes long; a session needs only the places of failure. `Excerpt` reads the
log as a stream, line by line, and keeps windows of lines around the **markers** (`MARKERS`, in this order - the first
that matches a line decides its window):

- an exit code (`Process completed with exit code 2.`): the `EXIT_BEFORE` lines before it - what the step printed last;
- the time limit of a job or a step (`has exceeded the maximum execution time`, `The operation was canceled`, `timed
  out`): the lines before it;
- GitHub's annotation `##[error]`;
- a Python traceback (`Traceback (most recent call last):`) and pytest's sections `FAILURES` / `ERRORS`: the
  `BLOCK_AFTER` lines after it;
- pytest's short summary lines `FAILED <test>` / `ERROR <test>`, its assertion lines `E   ...` and the last line of a
  Python exception (`ValueError: ...`, `AssertionError`).

Each line loses the time prefix, ANSI colours and control characters; a line longer than `LINE_CHARS` is cut. Windows
that overlap are joined, adjacent ones stay apart. A log without any marker yields its last `TAIL_LINES` lines.

**Bounds**: one job's excerpts hold at most `lines` lines and `size` bytes (`JOB_LINES`, `JOB_BYTES` by default). The
first half of the budget keeps the first windows (the first failure is usually the cause), the second half the last
ones (what ended the job); windows in between are left out, a window too large for its half keeps its last lines, and a
cut line counts as well: `cut` then says that the excerpts are not complete. Memory stays bounded by the budget: an
incomplete line keeps at most `PARTIAL_BYTES`, and the lines before the current one at most `max(EXIT_BEFORE,
TAIL_LINES)`.

`Excerpt.feed` is plain CPU work on one piece of the stream; the reader (`actions.LogSink`) runs it off the event loop
(`bulkio.run`) one piece at a time.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

JOB_LINES = 150
JOB_BYTES = 12 * 1024
LINE_CHARS = 400
"""A longer line is cut to this many characters and ends with `CUT_MARK`."""
CUT_MARK = " [...]"
TAIL_LINES = 40
EXIT_BEFORE = 25
BLOCK_AFTER = 30
PARTIAL_BYTES = 4 * LINE_CHARS
"""At most this much of one line is kept while its end has not arrived (the rest of an endless line is dropped)."""

TIME_PREFIX_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z ")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


@dataclass(frozen=True)
class Marker:
    """A kind of failure line and its window: `before` lines before it, `after` lines after it."""

    name: str
    pattern: re.Pattern[str]
    before: int
    after: int


MARKERS = (
    Marker("exit_code", re.compile(r"exit code [0-9]+"), EXIT_BEFORE, 0),
    Marker(
        "timeout",
        re.compile(r"has exceeded the maximum execution time|The operation was canceled|[Tt]imed out"),
        10,
        2,
    ),
    Marker("error", re.compile(r"^##\[error\]"), 4, 2),
    Marker("traceback", re.compile(r"^Traceback \(most recent call last\):"), 1, BLOCK_AFTER),
    Marker("pytest_section", re.compile(r"^=+ (FAILURES|ERRORS) =+$"), 0, BLOCK_AFTER),
    Marker("pytest_summary", re.compile(r"^(FAILED|ERROR) [^ ]"), 0, 1),
    Marker("assertion", re.compile(r"^E {2,}"), 3, 1),
    Marker("exception", re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception)(: |$)"), 3, 1),
)


def clean(raw: str) -> tuple[str, bool]:
    """A log line without time prefix, colours and control characters, cut to `LINE_CHARS`; whether it was cut."""
    line = CONTROL_RE.sub("", ANSI_RE.sub("", TIME_PREFIX_RE.sub("", raw.rstrip("\r"))))
    if len(line) > LINE_CHARS:
        return line[:LINE_CHARS] + CUT_MARK, True
    return line, False


def marker_of(line: str) -> Marker | None:
    """The first marker (`MARKERS`) that matches a cleaned line."""
    for marker in MARKERS:
        if marker.pattern.search(line):
            return marker
    return None


def _size(line: str) -> int:
    return len(line.encode("utf-8")) + 1


@dataclass
class Window:
    """Consecutive lines of the log; `first` is the number of the first one (1-based)."""

    first: int
    lines: list[str] = field(default_factory=list)

    @property
    def last(self) -> int:
        return self.first + len(self.lines) - 1

    @property
    def size(self) -> int:
        return sum(_size(line) for line in self.lines)

    def as_json(self) -> dict[str, Any]:
        return {"line": self.first, "text": "\n".join(self.lines)}


@dataclass
class _Half:
    """The windows of one half of the budget and what they use."""

    lines: int
    size: int
    windows: deque[Window] = field(default_factory=deque)
    used_lines: int = 0
    used_size: int = 0

    def fits(self, window: Window) -> bool:
        return self.used_lines + len(window.lines) <= self.lines and self.used_size + window.size <= self.size

    def add(self, window: Window) -> None:
        self.windows.append(window)
        self.used_lines += len(window.lines)
        self.used_size += window.size

    def drop_first(self) -> None:
        window = self.windows.popleft()
        self.used_lines -= len(window.lines)
        self.used_size -= window.size


def trim(window: Window, lines: int, size: int) -> bool:
    """Keep only the last lines of `window` that fit `lines` and `size`; whether lines were dropped or cut. A last line
    larger than `size` alone keeps its beginning that fits, so the window never ends up empty."""
    dropped = False
    while window.lines and (len(window.lines) > lines or window.size > size):
        if len(window.lines) == 1 and lines >= 1:
            line = window.lines[0]
            while line and _size(line) > size:
                line = line[:-1]
            window.lines[0] = line
            return True
        window.lines.pop(0)
        window.first += 1
        dropped = True
    return dropped


class Excerpt:
    """The excerpts of one job log, fed piece by piece (module docstring)."""

    def __init__(self, *, lines: int = JOB_LINES, size: int = JOB_BYTES) -> None:
        self.lines, self.size = lines, size
        self.head = _Half(lines // 2, size // 2)
        self.tail = _Half(lines - lines // 2, size - size // 2)
        self.head_open = True
        self.recent: deque[tuple[int, str]] = deque(maxlen=max(EXIT_BEFORE, TAIL_LINES))
        self.number = 0
        self.current: Window | None = None
        self.emitted = 0
        """The number of the last line a window took."""
        self.after = 0
        self.partial = b""
        self.matched = False
        self.cut = False

    def feed(self, data: bytes) -> None:
        """One piece of the log (any split, also inside a line or a UTF-8 character)."""
        pieces = (self.partial + data).split(b"\n")
        self.partial = pieces.pop()[:PARTIAL_BYTES]
        for piece in pieces:
            self._line(piece.decode("utf-8", "replace"))

    def finish(self) -> tuple[list[dict[str, Any]], bool]:
        """The excerpts in the order of the log and whether they are cut (module docstring)."""
        if self.partial:
            self._line(self.partial.decode("utf-8", "replace"))
            self.partial = b""
        self._close()
        if not self.matched:
            last = list(self.recent)[-TAIL_LINES:]
            if last:
                window = Window(last[0][0], [line for _number, line in last])
                self.cut = trim(window, self.lines, self.size) or self.cut
                return [window.as_json()], self.cut
            return [], self.cut
        windows = [*self.head.windows, *self.tail.windows]
        return [window.as_json() for window in windows], self.cut

    def _line(self, raw: str) -> None:
        line, shortened = clean(raw)
        self.cut = self.cut or shortened
        self.number += 1
        self.recent.append((self.number, line))
        marker = marker_of(line)
        if marker is not None:
            self.matched = True
            self._open(marker.before)
            self.after = max(self.after, marker.after)
            return
        if self.current is None:
            return
        if self.after > 0:
            self._append(line)
            self.after -= 1
        if self.after == 0:
            self._close()

    def _open(self, before: int) -> None:
        """Bring the window up to the current line, with `before` lines before it that no window took yet. An open
        window holds every line up to the one before (it takes each line while it is open), so it simply goes on."""
        start = max(self.number - before, self.emitted + 1, self.recent[0][0])
        if self.current is None:
            self.current = Window(start)
        for number, line in self.recent:
            if number >= start and number > self.emitted:
                self._append(line)

    def _append(self, line: str) -> None:
        window = self.current
        assert window is not None
        if len(window.lines) >= self.lines // 2:
            # a long run of failure lines: the next window starts here (the halves keep their first and last ones)
            following = window.last + 1
            self._close()
            window = self.current = Window(following)
        window.lines.append(line)
        self.emitted = window.last

    def _close(self) -> None:
        window, self.current = self.current, None
        if window is None:
            return
        if self.head_open and self.head.fits(window):
            self.head.add(window)
            return
        self.head_open = False
        half = self.tail
        self.cut = trim(window, half.lines, half.size) or self.cut
        half.add(window)
        while half.used_lines > half.lines or half.used_size > half.size:
            half.drop_first()
            self.cut = True
