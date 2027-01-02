"""The diagnosis of a screen connection (`agent-platform vnc --trace FILE`, ADR-106 section 4c).

A viewer that leaves says nothing about its reason. The trace shows what went over the connection before: one JSON line
per RFB message (RFC 6143 section 7.3 on) between the viewer and the screen, from the moment the viewer was accepted:

    {"ms": 15440, "from": "screen", "type": "ServerCutText", "size": 8}

`ms` is when the message began, `size` its bytes with its type. Nothing of a message's content is written: no picture,
no key, no pointer position, no text of a clipboard; the handshake with the password is over before the trace begins.
A message whose length this module does not know ends the reading of its direction: every later chunk of it is a line
of the type `unread`. So does a picture whose pixels may be of another size, because the viewer changed them while an
update could be on its way, or could have changed them after a message of its own that was not read: nothing in the
stream tells which, and a wrong guess would read the picture's bytes as types and lengths.
The last line, `from` `tool`, names why the connection ended here (`local` of the result).

The file is made only when the option asks for it, each time a new one, readable by its user alone. A line that cannot
be written is left out: the diagnosis never ends the connection it watches.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import struct
import tempfile
import time
from collections.abc import Callable, Generator

from agent_platform.errors import PlatformError
from agent_runner.vnc.tunnel import Writer

VIEWER, SCREEN, TOOL = "viewer", "screen", "tool"
UNREAD = "unread"
INCOMPLETE = "incomplete"
RAW, COPY, ZLIB, ZRLE = 0, 1, 6, 16
LAST_RECTANGLE, CURSOR, X_CURSOR = -224, -239, -240
WITHOUT_DATA = frozenset({-223, -232})
"""The rectangles that are only their header: the size of the desktop and the position of the pointer."""
FIXED = {3: ("FramebufferUpdateRequest", 9), 4: ("KeyEvent", 7), 5: ("PointerEvent", 5)}
"""The viewer's messages of one length: the bytes after the type."""

Steps = Generator[int, bytes, None]
"""Reads one direction: yields how many bytes come next, as a negative number when only their count matters; gets those
bytes (none of the ones it only counts). It returns at a message it cannot read."""
Done = Callable[[str], None]
"""Names the message the direction just read to its end."""


def _u16(data: bytes) -> int:
    return int(struct.unpack(">H", data)[0])


def _u32(data: bytes) -> int:
    return int(struct.unpack(">I", data)[0])


def _text(data: bytes) -> int:
    """The bytes of a clipboard text: a negative length is that of the extended form."""
    return abs(int(struct.unpack(">i", data)[0]))


class Stream:
    """One direction, cut into its messages by `steps`; `note(began, type, size)` gets each one."""

    def __init__(self, note: Callable[[float, str, int], None], steps: Callable[[Done], Steps]) -> None:
        self.note = note
        self.size = 0
        self.began = 0.0
        self.held = b""
        reading = steps(self._done)
        self.want: int | None = next(reading)
        self.resume = reading.send
        self.left = abs(self.want)

    def _done(self, name: str) -> None:
        self.note(self.began, name, self.size)
        self.size = 0

    def passed(self, data: bytes, now: float) -> None:
        """The bytes that went over the connection next, at the time `now`."""
        while data:
            if self.want is None:
                self.note(now, UNREAD, len(data))
                return
            if not self.size:
                self.began = now
            part, data = data[: self.left], data[self.left :]
            self.size += len(part)
            self.left -= len(part)
            if self.want > 0:
                self.held += part
            while self.want is not None and not self.left:
                self._go_on()

    def _go_on(self) -> None:
        held, self.held = self.held, b""
        try:
            self.want = self.resume(held)
        except StopIteration:
            self.want = None
            return
        self.left = abs(self.want)

    def end(self) -> None:
        """Name a message the connection ended in."""
        if self.size:
            self._done(INCOMPLETE)


class Trace:
    """The trace of one connection, written to the open file `descriptor` (module docstring)."""

    def __init__(self, descriptor: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.descriptor = descriptor
        self.clock = clock
        self.joined = clock()
        self.pixel = 0
        """The bytes of a pixel, as the viewer last asked for, else as the screen says them; 0 before both."""
        self.asked = False
        """Whether the viewer asked for a picture, so an update may be on its way at any time from then on."""
        self.unsure = False
        """Whether an update may have pixels of another size than `pixel`: it changed after that, or the viewer's
        direction is not read any more."""
        self.viewer = Stream(lambda began, name, size: self._line(began, VIEWER, name, size), self._viewer)
        self.screen = Stream(lambda began, name, size: self._line(began, SCREEN, name, size), self._screen)

    def _line(self, at: float, source: str, name: str, size: int) -> None:
        line = {"ms": round((at - self.joined) * 1000), "from": source, "type": name, "size": size}
        with contextlib.suppress(OSError):
            os.write(self.descriptor, json.dumps(line).encode() + b"\n")

    def join(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, early: bytes
    ) -> tuple[TracedReader, TracedWriter]:
        """The viewer's connection, traced from now on; `early`: what the screen said already."""
        self.joined = self.clock()
        self.screen.passed(early, self.joined)
        return TracedReader(self, reader), TracedWriter(self, writer)

    def end(self, local: str) -> None:
        self.viewer.end()
        self.screen.end()
        self._line(self.clock(), TOOL, local, 0)

    def _viewer(self, done: Done) -> Steps:
        yield -1
        done("ClientInit")
        while True:
            kind = (yield 1)[0]
            if kind in FIXED:
                name, size = FIXED[kind]
                self.asked = self.asked or kind == 3
                yield -size
            elif kind == 0:
                name = "SetPixelFormat"
                pixel = (yield 19)[3] // 8
                self.unsure = self.unsure or (self.asked and pixel != self.pixel)
                self.pixel = pixel
            elif kind == 2:
                name = "SetEncodings"
                yield -4 * _u16((yield 3)[1:])
            elif kind == 6:
                name = "ClientCutText"
                yield -_text((yield 7)[3:])
            else:
                self.unsure = True  # a change of the pixels would not be seen any more
                done(f"type {kind}")
                return
            done(name)

    def _screen(self, done: Done) -> Steps:
        init = yield 24
        self.pixel = self.pixel or init[4] // 8
        yield -_u32(init[20:])
        done("ServerInit")
        while True:
            kind = (yield 1)[0]
            if kind == 0:
                unknown = yield from self._rectangles()
                if unknown is not None:
                    done(f"FramebufferUpdate, encoding {unknown}")
                    return
                name = "FramebufferUpdate"
            elif kind == 1:
                name = "SetColourMapEntries"
                yield -6 * _u16((yield 5)[3:])
            elif kind == 2:
                name = "Bell"
            elif kind == 3:
                name = "ServerCutText"
                yield -_text((yield 7)[3:])
            else:
                done(f"type {kind}")
                return
            done(name)

    def _rectangles(self) -> Generator[int, bytes, int | None]:
        """Read the rectangles of an update; the encoding whose length is unknown here, else None."""
        for _ in range(_u16((yield 3)[1:])):
            width, height, encoding = struct.unpack(">4xHHi", (yield 12))
            mask = (width + 7) // 8 * height
            if self.unsure and encoding in (RAW, CURSOR):
                return int(encoding)
            if encoding == RAW:
                yield -width * height * self.pixel
            elif encoding == COPY:
                yield -4
            elif encoding in (ZLIB, ZRLE):
                yield -_u32((yield 4))
            elif encoding == CURSOR:
                yield -(width * height * self.pixel + mask)
            elif encoding == X_CURSOR:
                yield -(6 + 2 * mask) if mask else 0
            elif encoding == LAST_RECTANGLE:
                break
            elif encoding not in WITHOUT_DATA:
                return int(encoding)
        return None


class TracedReader:
    """What the viewer sends, traced as it is read."""

    def __init__(self, trace: Trace, reader: asyncio.StreamReader) -> None:
        self.trace = trace
        self.reader = reader

    async def read(self, size: int, /) -> bytes:
        data = await self.reader.read(size)
        self.trace.viewer.passed(data, self.trace.clock())
        return data


class TracedWriter:
    """What the screen sends, traced as it is written to the viewer."""

    def __init__(self, trace: Trace, writer: Writer) -> None:
        self.trace = trace
        self.writer = writer

    def write(self, data: bytes) -> None:
        self.trace.screen.passed(data, self.trace.clock())
        self.writer.write(data)

    async def drain(self) -> None:
        await self.writer.drain()


def _replaceable(path: str) -> bool:
    """Whether an earlier file stands at `path`, False for nothing; `OSError` for a link, a folder or a device, and for
    a file its user may not write."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(found.st_mode):
        raise FileExistsError(path)
    os.close(os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK))  # changes nothing in the file
    return True


def _discard(descriptor: int, name: str) -> None:
    """Close the new file and remove its `name`, unless another program's file stands there by now (the system has no
    call that looks and removes in one step). Only a failure leads here, and that is what the caller reports: a name
    the system does not let go stays as an empty file."""
    with contextlib.suppress(OSError):
        if os.path.samestat(os.lstat(name), os.fstat(descriptor)):
            os.unlink(name)
    with contextlib.suppress(OSError):
        os.close(descriptor)


def create(path: str) -> int:
    """The trace's file, always a new one of the mode 0600; `output_unwritable` when it cannot be made. An earlier file
    is replaced in one step and only when its user may write it (`_replaceable`), and stays as it was when that fails;
    what another program puts in its place after that look is replaced with it. Where nothing stood, the name is taken
    only while it is free: whatever appeared there meanwhile stays."""
    try:
        if _replaceable(path):
            descriptor, name = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".vnc-trace-")
        else:
            descriptor, name = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), path  # follows no link
        try:
            os.fchmod(descriptor, 0o600)  # whatever the umask took away
            if name != path:
                os.replace(name, path)
        except BaseException:
            _discard(descriptor, name)
            raise
        return descriptor
    except OSError:
        raise PlatformError("invalid_argument", reason="output_unwritable", file=path) from None
