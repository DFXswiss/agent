"""The form and the events of a provider's answer, read while it is streamed on: one rule for the meters of both
agent programs (``gateway.UsageMeter``, ``responses_usage.ResponsesMeter``).

``AnswerReader`` takes the answer in chunks split at any byte:

* **Form.** Read from the answer itself, never from its ``Content-Type``: a JSON answer is an object and begins with
  ``{``, which no line of an event stream does. A UTF-8 byte order mark and white space before it are passed over.
* **Event stream.** A line ends at ``\\r\\n``, ``\\r`` or ``\\n`` and an empty line ends an event. One byte order mark
  at the start of a line is dropped, as the first program's SDK does (a line of only that is empty). The value of a
  field loses one leading space, and the ``data`` lines of an event are joined by ``\\n``. Comments and other fields
  are ignored. An event the answer ends in without its empty line is given by ``finish``.
* **Bounds.** Checked before anything is kept: a JSON answer by all its bytes, also what stands before it; an event by
  its data and the line being read, without line ends. What is above its bound is not kept (``unread``), and the events
  after such a one are read on. White space before the first other byte is read as lines of a stream until that byte
  decides the form: a line of it above the bound of an event counts in a stream, and in JSON only all bytes do.

Pure module, standard library only.
"""

from __future__ import annotations

import re

BOM = b"\xef\xbb\xbf"
SPACE = b" \t\r\n"
LINE_END_RE = re.compile(rb"\r\n|\r|\n")
Event = tuple[bytes, bytes | None]
"""The name of an event (its ``event`` field, cut to 256 bytes) and its data; None when it has no ``data`` line."""


class AnswerReader:
    """Reads one answer (module docstring)."""

    def __init__(self, *, max_json: int, max_event: int) -> None:
        self.json: bool | None = None
        """The answer is a JSON object, not an event stream; None before its first byte that is no white space."""
        self.marked = False
        """The answer begins with a byte order mark."""
        self._over = False
        """A part of the answer was above its bound (`unread`)."""
        self._max_json = max_json
        self._max_event = max_event
        self._size = 0
        self._first: bytes | None = b""
        """The first bytes while they may still be a byte order mark; None once that is decided."""
        self._buffer = bytearray()
        """The JSON answer, or the line being read."""
        self._head = b""
        """The first bytes of the line being read, also of one that is not kept."""
        self._cr = False
        """The last chunk ended with ``\\r``: a ``\\n`` that follows belongs to the same line end."""
        self._name = b""
        self._data = bytearray()
        self._has_data = False
        self._skipping = False
        """The rest of the event being read is not kept."""

    @property
    def unread(self) -> bool:
        """A part of the answer was above its bound; known only with its form, since the bounds differ."""
        return self._over and self.json is not None

    @property
    def unfinished(self) -> bool:
        """An event has data but no empty line yet, a line with more than white space has no end, or the answer has
        only the first one or two bytes of a byte order mark."""
        if self.json is None:
            return bool(self._first)
        return self._has_data or bool(self._buffer.strip())

    @property
    def text(self) -> bytes:
        """The JSON answer as far as it is kept."""
        return bytes(self._buffer) if self.json else b""

    def feed(self, chunk: bytes) -> list[Event]:
        """The events that end in this chunk."""
        self._size += len(chunk)
        if self.json is None:
            chunk = self._start(chunk)
        if not chunk:
            return []
        if not self.json:
            return self._lines(chunk)
        if self._size > self._max_json:
            self._over = True
            self._buffer.clear()
        else:
            self._buffer += chunk
        return []

    def finish(self) -> list[Event]:
        """The event a stream ends in without its empty line."""
        found = self._line() if self._head else None
        found = found or self._event()
        return [] if found is None else [found]

    def clear(self) -> None:
        """Keeps nothing more of the answer."""
        self._buffer.clear()
        self._data.clear()
        self._has_data = False

    def _start(self, chunk: bytes) -> bytes:
        """The first bytes: decides the form at the first one that is neither mark nor white space, and returns what
        is to be read. Until then that is read as lines of a stream (``feed``), and forgotten when it is JSON."""
        rest = chunk
        if self._first is not None:
            chunk = self._first + chunk
            if len(chunk) < len(BOM) and BOM.startswith(chunk):
                self._first = chunk
                return b""
            self._first = None
            self.marked = chunk.startswith(BOM)
            rest = chunk.removeprefix(BOM)
        rest = rest.lstrip(SPACE)
        if not rest:
            return chunk
        self.json = rest.startswith(b"{")
        if not self.json:
            return chunk
        self._buffer.clear()
        self._head = b""
        self._over = self._skipping = False
        return rest

    def _lines(self, chunk: bytes) -> list[Event]:
        if self._cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self._cr = chunk.endswith(b"\r")
        *ended, rest = LINE_END_RE.split(chunk)
        found: list[Event] = []
        for part in ended:
            self._keep(part)
            event = self._line()
            if event is not None:
                found.append(event)
        self._keep(rest)
        return found

    def _keep(self, part: bytes) -> None:
        self._head += part[: len(BOM) + 1 - len(self._head)]
        if self._skipping:
            return
        if len(self._data) + len(self._buffer) + len(part) > self._max_event:
            self._skipping = self._over = True
            self.clear()
            return
        self._buffer += part

    def _line(self) -> Event | None:
        """The end of a line; the event it ends."""
        line, empty = bytes(self._buffer).removeprefix(BOM), self._head in (b"", BOM)
        self._buffer.clear()
        self._head = b""
        if empty:
            return self._event()
        if self._skipping:
            return None
        name, _, value = line.partition(b":")
        value = value.removeprefix(b" ")
        if name == b"event":
            self._name = value[:256]
        elif name == b"data":
            if self._has_data:
                self._data += b"\n"
            self._has_data = True
            self._data += value
        return None

    def _event(self) -> Event | None:
        """The end of an event; None for one without any field, or that was too long to read."""
        found = (self._name, bytes(self._data) if self._has_data else None)
        skipped = self._skipping
        self._name = b""
        self._data.clear()
        self._has_data = self._skipping = False
        return None if skipped or found == (b"", None) else found
