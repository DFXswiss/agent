"""A screen without a display: the tool as its own VNC viewer (ADR-5546; RFC 6143, standard library only).

`agent-platform vnc ... --output FILE [--key K] [--type TEXT] [--click X,Y[,BUTTON]] [--move X,Y] [--scroll X,Y,DIR]
[--pause S]` opens the screen like every `vnc` command (`agent_platform.vnc`), but joins no viewer of a person: the
tool itself is the RFB client of the device's VNC server inside the tunnel. It authenticates with the one-time password
(`vnc.authenticate`), then

1. says ClientInit (shared) and reads ServerInit: the size of the screen, at most `MAX_PIXELS`;
2. asks for pixels of 32 bits in true colour and the encoding Raw only, so every picture is plain pixels;
3. sends the events the command names, in the order of the command line: a key (`--key`, a name of `KEYS`, one
   character, or several joined by `+`: `ctrl+a`), a text (`--type`, character by character), a click, a move or a
   turn of the wheel at a point in pixels, a pause. Between two events it waits `EVENT_SECONDS`, and `SETTLE_SECONDS`
   after the last one, reading the stream meanwhile, so the screen shows their effect;
4. with `--output` asks for one whole, non-incremental picture, reads it and writes it as a PNG file.

Then it closes the connection: each command opens the screen once. The agent looks at the file, decides and runs the
next command; what is on the screen stays with its target (the login, the browser, the Mac).

Nothing of the screen is printed or logged: the picture is only in the file the command names, the keys only in the
command that sent them.
"""

from __future__ import annotations

import asyncio
import struct
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_platform.errors import PlatformError
from agent_runner.vnc.tunnel import CHUNK

MAX_PIXELS = 16 * 1024 * 1024
"""The largest screen read: 64 MiB of pixels (a 5K display has 14.7 million)."""
MAX_EVENTS = 256
MAX_TEXT = 4096
MAX_PAUSE_S = 30.0
MAX_NAME = 4096
MAX_CUT_TEXT = 16 * 1024 * 1024
EVENT_SECONDS = 0.05
SETTLE_SECONDS = 1.0
PICTURE_SECONDS = 120.0
"""How long the whole picture may take to arrive."""
KEYS: Mapping[str, int] = {
    "backspace": 0xFF08,
    "tab": 0xFF09,
    "return": 0xFF0D,
    "enter": 0xFF0D,
    "escape": 0xFF1B,
    "esc": 0xFF1B,
    "insert": 0xFF63,
    "delete": 0xFFFF,
    "home": 0xFF50,
    "end": 0xFF57,
    "pageup": 0xFF55,
    "pagedown": 0xFF56,
    "left": 0xFF51,
    "up": 0xFF52,
    "right": 0xFF53,
    "down": 0xFF54,
    "space": 0x20,
    "shift": 0xFFE1,
    "ctrl": 0xFFE3,
    "control": 0xFFE3,
    "alt": 0xFFE9,
    "meta": 0xFFE7,
    "super": 0xFFEB,
    "cmd": 0xFFEB,
    **{f"f{number}": 0xFFBD + number for number in range(1, 13)},
}
"""The keys with a name (X11 keysyms, RFC 6143 section 7.5.4); every other key is its one character."""
BUTTONS: Mapping[str, int] = {"left": 1, "middle": 2, "right": 4}
WHEEL: Mapping[str, int] = {"up": 8, "down": 16}
PIXEL_FORMAT = struct.pack(">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
"""32 bits a pixel, little endian, true colour: the bytes blue, green, red and one unused."""
RAW = 0


class Ended(Exception):
    """The screen's stream said something this client does not read (`reason`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Event:
    """One step of a command: `kind` `key`, `type`, `click`, `move`, `scroll` or `pause` and its value."""

    kind: str
    value: str


@dataclass(frozen=True)
class View:
    """What a command does on the screen: its events in order and the file of the picture (None: no picture)."""

    events: tuple[Event, ...] = ()
    output: str | None = None


def _invalid() -> PlatformError:
    return PlatformError("invalid_argument", reason="vnc_view")


def keysym(char: str) -> int:
    """The keysym of one character: Latin-1 as it is, every other one by its Unicode number."""
    code = ord(char)
    if char == "\n":
        return KEYS["return"]
    if char == "\t":
        return KEYS["tab"]
    if code < 0x20 or 0x7F <= code < 0xA0:
        raise _invalid()
    return code if code < 0x100 else 0x01000000 + code


def key_codes(spec: str) -> list[int]:
    """The keysyms of `--key`: a name of `KEYS`, one character, or several of them joined by `+` (held together)."""
    if spec == "+":
        return [keysym("+")]
    codes = []
    for part in spec.split("+"):
        named = KEYS.get(part.lower())
        if named is None and len(part) != 1:
            raise _invalid()
        codes.append(named if named is not None else keysym(part))
    return codes


def point(value: str, extras: Mapping[str, int] | None = None, default: str | None = None) -> tuple[int, int, int]:
    """`X,Y` or `X,Y,WORD` of an event: the point in pixels and the number of `WORD` in `extras` (0 without one)."""
    parts = value.split(",")
    word = default
    if extras is not None and len(parts) == 3:
        word = parts.pop()
    if len(parts) != 2 or not all(part.isascii() and part.isdigit() and len(part) <= 5 for part in parts):
        raise _invalid()
    if word is not None and (extras is None or word not in extras):
        raise _invalid()
    return int(parts[0]), int(parts[1]), 0 if word is None or extras is None else extras[word]


def pause_of(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise _invalid() from None
    if not 0 <= seconds <= MAX_PAUSE_S:
        raise _invalid()
    return seconds


def key_event(code: int, down: bool) -> bytes:
    return struct.pack(">BBxxI", 4, 1 if down else 0, code)


def pointer_event(mask: int, x: int, y: int) -> bytes:
    return struct.pack(">BBHH", 5, mask, x, y)


def messages(event: Event, width: int, height: int) -> list[bytes]:
    """The RFB messages of one event on a screen of `width` x `height` (`invalid_argument` for a point outside it);
    none for a pause."""
    if event.kind == "key":
        codes = key_codes(event.value)
        return [key_event(code, True) for code in codes] + [key_event(code, False) for code in reversed(codes)]
    if event.kind == "type":
        if len(event.value) > MAX_TEXT:
            raise _invalid()
        return [key_event(keysym(char), down) for char in event.value for down in (True, False)]
    if event.kind == "pause":
        pause_of(event.value)
        return []
    if event.kind not in ("click", "move", "scroll"):
        raise _invalid()
    extras = {"click": BUTTONS, "scroll": WHEEL}.get(event.kind)
    x, y, mask = point(event.value, extras, "left" if event.kind == "click" else None)
    if event.kind == "scroll" and mask == 0:
        raise _invalid()
    if x >= width or y >= height:
        raise _invalid()
    moved = pointer_event(0, x, y)
    return [moved] if event.kind == "move" else [moved, pointer_event(mask, x, y), moved]


def checked(events: Sequence[Event]) -> tuple[Event, ...]:
    """`events` as a command may name them, before any screen is asked for (`invalid_argument` otherwise)."""
    if len(events) > MAX_EVENTS:
        raise _invalid()
    for event in events:
        messages(event, 65536, 65536)
    return tuple(events)


def png(width: int, height: int, pixels: bytes | bytearray) -> bytes:
    """The PNG file of `pixels` (`PIXEL_FORMAT`, row by row): 8 bits of red, green and blue."""
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = pixels[2::4], pixels[1::4], pixels[0::4]
    stride = width * 3
    rows = b"".join(b"\0" + rgb[start : start + stride] for start in range(0, len(rgb), stride))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b"")


class Screen:
    """The RFB client of one authenticated device stream (`vnc.DeviceStream`; module docstring)."""

    def __init__(self, device: Any) -> None:
        self.device = device
        self.width = 0
        self.height = 0
        self.pixels = bytearray()
        self.pictures = 0
        """The whole updates read so far."""

    async def send(self, data: bytes) -> None:
        for start in range(0, len(data), CHUNK):
            await self.device.send(data[start : start + CHUNK])

    async def start(self) -> None:
        """ClientInit, ServerInit, the pixel format and the encoding (module docstring points 1 and 2)."""
        await self.send(b"\x01")
        self.width, self.height = struct.unpack(">HH", await self.device.read(4))
        await self.device.read(16)
        (name,) = struct.unpack(">I", await self.device.read(4))
        if name > MAX_NAME or self.width * self.height > MAX_PIXELS or 0 in (self.width, self.height):
            raise Ended("screen_size")
        await self.device.read(name)
        self.pixels = bytearray(self.width * self.height * 4)
        await self.send(struct.pack(">Bxxx", 0) + PIXEL_FORMAT + struct.pack(">BxHi", 2, 1, RAW))

    async def message(self) -> None:
        """Read one message of the server to its end."""
        kind = (await self.device.read(1))[0]
        if kind == 0:
            (count,) = struct.unpack(">xH", await self.device.read(3))
            for _ in range(count):
                x, y, width, height, encoding = struct.unpack(">HHHHi", await self.device.read(12))
                if encoding != RAW or x + width > self.width or y + height > self.height:
                    raise Ended("encoding")
                data = await self.device.read(width * height * 4)
                for row in range(height):
                    start = ((y + row) * self.width + x) * 4
                    self.pixels[start : start + width * 4] = data[row * width * 4 : (row + 1) * width * 4]
            self.pictures += 1
        elif kind == 1:
            (count,) = struct.unpack(">xHH", await self.device.read(5))[1:]
            await self.device.read(count * 6)
        elif kind == 2:
            return
        elif kind == 3:
            (size,) = struct.unpack(">xxxI", await self.device.read(7))
            if size > MAX_CUT_TEXT:
                raise Ended("message")
            await self.device.read(size)
        else:
            raise Ended("message")

    async def rest(self, seconds: float) -> None:
        """Wait `seconds`, reading what the server says meanwhile."""
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while await self.device.ready(end - loop.time()):
            await self.message()

    async def act(self, events: Sequence[Event]) -> None:
        """Send `events` in order (module docstring point 3)."""
        for event in events:
            await self.send(b"".join(messages(event, self.width, self.height)))
            await self.rest(pause_of(event.value) if event.kind == "pause" else EVENT_SECONDS)
        if events:
            await self.rest(SETTLE_SECONDS)

    async def picture(self) -> bytes:
        """The whole screen as it is now, as a PNG file (module docstring point 4)."""
        seen = self.pictures
        await self.send(struct.pack(">BBHHHH", 3, 0, 0, 0, self.width, self.height))
        async with asyncio.timeout(PICTURE_SECONDS):
            while self.pictures == seen:
                await self.message()
        return await asyncio.to_thread(png, self.width, self.height, bytes(self.pixels))


async def look(device: Any, view: View) -> tuple[dict[str, Any], bytes | None]:
    """Do what `view` names on the authenticated `device` stream: `{width, height, events}` of the screen and, when
    the view names a file, its picture as a PNG file's bytes."""
    screen = Screen(device)
    await screen.start()
    await screen.act(view.events)
    found: dict[str, Any] = {"width": screen.width, "height": screen.height, "events": len(view.events)}
    return found, None if view.output is None else await screen.picture()


def written(found: dict[str, Any], data: bytes | None, view: View) -> dict[str, Any]:
    """The result of `look` with its picture written to the view's file (`output`, `bytes`)."""
    if data is None or view.output is None:
        return found
    Path(view.output).write_bytes(data)
    return {**found, "output": view.output, "bytes": len(data)}
