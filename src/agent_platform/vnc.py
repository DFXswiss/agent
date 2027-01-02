"""The screen of a sandbox by VNC when a process needs a human (ADR-106; rule E-39 of the client: "ich
will keinen link, ich will dass du alles erledigst und wenn ich eingreifen muss dann gibst du mir kurz vnc").

`agent-platform vnc (--login REQUEST | --session ID | --task ID | --mac SESSION | --join REQUEST | --pass REQUEST)
[--wait S] [--trace FILE] [--output FILE] [--key K] [--type TEXT] [--click X,Y] [--move X,Y] [--scroll X,Y,DIR]
[--pause S]`:

1. The agent of a person opens the screen for its user (ADR-106 section 3b, the owner's decision of 2026-12-27): after
   the command the screen stands in front of the person, connected. The person does nothing before that. The tool signs
   as itself; the device and the hub admit the request of an active agent of the user for that user's own targets only,
   and the tunnel only to the agent that sent the request. Of the agents paired to a platform session only the hosted
   orchestrator opens one, with full access (point 10).
2. The target: `--login` the `claude.login` request whose check for humans waits (its device), `--session` the
   session whose platform browser is open (the session's device), `--task` the newest open platform browser of the
   task's sessions, `--mac` the dedicated Mac a session works on (the session's device, ADR-325 section 4).
3. The tool sends `vnc.open {kind, id}` (sealed to the device, slot = the target) and waits up to `--wait` seconds for
   `{step: "vnc", key, password}`; a failure is `device_request_failed` with its code (`no_screen`, `forbidden`, ...).
4. It listens on `127.0.0.1` only (a free port) and opens the viewer itself, no link to click, no password to type:
   on macOS the built-in Screen Sharing, elsewhere `vncviewer` when installed. The viewer gets the one-time password
   from the tool (`open_viewer`): on macOS inside the address a script on the stdin of `osascript` opens, elsewhere
   through a pipe that `vncviewer` reads as its password file. The password is never in the result, in a file or in
   another program's arguments. Only where no viewer starts, the port and the password are printed on stderr for the
   person.
5. Every local connection first runs the RFB handshake with the tool itself (`admit`: RFB 3.3, 3.7 or 3.8 as the viewer
   asks, a higher 3.x such as the 3.889 of Screen Sharing as 3.8, VNC authentication with a fresh challenge of the
   tool); a connection that does not answer the one-time password is refused and closed, and the listener waits on
   (`Viewers`). Each failed handshake is told on stderr at once with its step and the version or type received. When no
   connection was joined, the result names the same under `handshake`; `local` is `handshake_failed` when the time
   for it ran out, `not_opened` when nothing connected in it, and `unpaired` or `refused` when the tunnel ended first.
   After a viewer the tool started itself was refused, it waits only `RETRY_SECONDS` more.
   The tool opens the hub's tunnel at once (`GET /v1/vnc/{request}`, signed; the
   records are encrypted with the key of step 3, `agent_runner.vnc.tunnel`), so the device is paired while the viewer
   starts; the tool reads the tunnel meanwhile, so its socket answers the hub's pings, and a device stream
   that ends or does not open meanwhile ends the bridge at once (`refused`). The first connection that answers the
   password is joined with the tunnel: the tool authenticates to the device's VNC server with the same password
   (`authenticate`) and only then tells the viewer that it was accepted; no further local connection is accepted. The
   command returns when the connection ends: the check passed (`ended`), idle, closed by the viewer, or the request's
   time ran out; the result names the device's reason, or the step `waiting` when the device sent none in time.
6. Only with `--trace` it writes type, size and time of every message of the joined connection to that file, for a
   diagnosis and never a content (`agent_platform.vnctrace`).
7. A tunnel the hub refuses or does not answer is tried again, signed anew (`hubend.steady`), and after that the screen
   is asked for once more with a new request (`take_over`). What still fails is `device_request_failed` `not_joined`
   with the hub's status and the device's own word.

8. A screen the person opened (in the web, or with the key that holds the person's identity) belongs to the person's
   agent with full access too (ADR-5429): `agent-platform vnc --join REQUEST` asks the device for the key of that
   screen with a follow-up of the person's `vnc.open` and bridges it as in points 4 to 6; the device serves one client
   end, so the agent takes the place the person's viewer would take. `agent-platform vnc --pass REQUEST` returns the
   one-time pass to that screen (`POST /v1/vnc/{request}/passes`), which the helper of the web's button presents. The
   hub decides both for an agent with full access only, writes the audit row `agent.proof` and tells the person. The
   pass is a result of the command the agent asked for; it is in no log and in no argument.

9. Without a viewer (ADR-5546): with `--output FILE` or an event (`--key`, `--type`, `--click`, `--move`, `--scroll`,
   `--pause`) the tool starts no viewer and listens nowhere. It is the viewer itself (`viewed`,
   `agent_platform.vncview`): it joins the tunnel, authenticates with the one-time password, sends the events in the
   order of the command line and writes the screen as a PNG file, then closes. So an agent sees a screen and works on
   it where no display is. Points 4 to 6 do not apply, and `--trace` is not taken with it.
10. In a session (the hosted orchestrator, ADR-5546) the screen opens only as in point 9, and the tunnel's WebSocket
   goes through the session's relay (`tunnel_connect`, `agent_platform.relaystream`). The hub decides the request
   and the client end for the hosted orchestrator with full access only, writes the audit row `agent.proof` and tells
   the person; the agent of every other session gets no screen.

`take_over` is the same for a login the tool follows itself (`subscriptions add|login --vnc`): when the device answers
`needs_human` with `vnc_available`, the tool opens the connection on its own and then follows the login again.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import io
import os
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes

from agent_platform import browser, relay, relaystream, vncview
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.devicereq import (
    LOGIN_KINDS,
    Keys,
    device_keys,
    finish,
    org_device_keys,
    resume,
    submit,
    wait,
)
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.hubend import Unjoined, steady
from agent_platform.sessions import session_row
from agent_platform.vnctrace import Trace, create
from agent_platform.vncview import View
from agent_platform.wsclient import HandshakeFailed
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.vnc.tunnel import (
    CLIENT,
    LOCAL_ERRORS,
    Connect,
    Socket,
    SocketClosed,
    Tunnel,
    TunnelBroken,
    close_writer,
    splice,
)

KIND = "vnc.open"
FEATURE = "vnc"
FINAL = frozenset({"done", "failed"})
STEPS = FINAL | {"vnc"}
HOST = "127.0.0.1"
ACCEPT_SECONDS = 120.0
PAIR_SECONDS = 120.0
HAND_OVER_PAIR_SECONDS = 15.0
"""How long `hand_over` waits for the device, which offered the screen before the person's page made the link."""
DEFAULT_WAIT_S = 60
TARGETS = ("login", "session", "task", "mac")
"""The options that name a screen the tool asks for itself."""
OPENED = ("join", "screen_pass")
"""The options that name a screen the person opened (`--join`, `--pass`: its `vnc.open` request)."""
NOT_JOINED = "not_joined"
REASON_SECONDS = 1
"""How long the tool looks for the device's own word after the hub did not take its end."""
PAIRED = '{"type":"paired"}'
RFB_VERSION = b"RFB 003.008\n"
PROTOCOL_VERSION = re.compile(rb"RFB (\d{3})\.(\d{3})\n")
VERSION_SECONDS = 10.0
"""How long a local connection may take to say its version, which a viewer does without its person."""
RETRY_SECONDS = 15.0
"""How long the tool still waits for another connection after the viewer it started itself was refused."""
VNC_AUTH = 2
CHALLENGE_BYTES = 16
ACCEPTED = struct.pack(">I", 0)
REFUSED = b"password refused"
UNREACHABLE = b"screen not reachable"
VERSION_REFUSED = b"protocol version not supported"
TYPE_REFUSED = b"security type not offered"
"""The reasons of an RFB failure: the viewer's answer was wrong, the device's screen did not accept the tool's handshake
after the viewer's answer was right, the viewer speaks no version 3, or it chose a type the tool did not offer."""
Opener = Callable[[int], str | None]
"""Starts the person's viewer for a port; which one, None when none started."""
VIEWER_SECONDS = 30.0
"""How long `osascript` may take to hand the address to Screen Sharing."""
PASSWORD_FILE_KEY = bytes([23, 82, 107, 6, 35, 78, 88, 7])
"""The fixed key every `vncviewer` reads its password file with (`vncpasswd`); it hides nothing."""


class Refused(Exception):
    """The device's VNC server did not accept the handshake (another version, no VNC authentication, or the
    password)."""


def _password_bytes(password: str) -> bytes:
    """The 8 bytes of a VNC password: its first 8, padded with zero bytes."""
    return password.encode("latin-1")[:8].ljust(8, b"\0")


def _des(raw: bytes, data: bytes) -> bytes:
    """DES of the RFB protocol: the key `raw` with the bits of each byte reversed."""
    key = bytes(int(f"{byte:08b}"[::-1], 2) for byte in raw)
    encryptor = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def vnc_response(password: str, challenge: bytes) -> bytes:
    """The answer to a VNC authentication challenge (RFC 6143 section 7.2.2)."""
    return _des(_password_bytes(password), challenge)


def password_file(password: str) -> bytes:
    """The content of a `vncviewer` password file, as `vncpasswd -f` writes it."""
    return _des(PASSWORD_FILE_KEY, _password_bytes(password))


class Failed(Exception):
    """A local connection whose handshake failed: at which `step` (`version`, `security_type`, `password`), why
    (`refused` by the tool, `closed` by the viewer, `timeout`, `ended` with the tunnel) and the version or type that was
    `received`. At the step `password` nothing received is named: that would be the answer to the challenge."""

    def __init__(self, step: str, reason: str, received: str | None = None) -> None:
        super().__init__(step, reason)
        self.step = step
        self.reason = reason
        self.received = received

    @property
    def slight(self) -> bool:
        """Whether it says little of the viewer: one that only looked (closed by itself, or said no version in time), or
        one the device's end cut off."""
        return self.reason in ("closed", "ended") or (self.step, self.reason) == ("version", "timeout")

    def result(self) -> dict[str, str]:
        """The field `handshake` of the command's result."""
        found = {"step": self.step, "reason": self.reason}
        return found if self.received is None else {**found, "received": self.received}


@dataclass(eq=False)
class Viewer:
    """A local connection and how far its handshake is: the `step` it is at, the handshake it speaks (`minor`: 3, 7 or
    8) and, at the end, its `answer` to the challenge."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    step: str = "version"
    minor: int = 8
    answer: bytes = b""

    def refuse(self, reason: bytes = REFUSED) -> None:
        """The RFB security result "failed", with its reason where the protocol has one (3.8); the connection is
        closed afterwards."""
        self.writer.write(struct.pack(">I", 1))
        if self.minor == 8:
            self.writer.write(_reason(reason))


def _say(line: str) -> None:
    """A line for the person on stderr, as well as it can be: a stderr that is gone or closed changes neither the
    command's end nor its exit code. One closed from the start takes nothing (`print` would write to stdout, where the
    result stands); one that fails is replaced, or its unwritten rest would fail the process when it exits."""
    if sys.stderr is None:
        return
    try:
        print(f"agent-platform: {line}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        sys.stderr = io.StringIO()  # needs no descriptor, which a process out of them could not open


class Late(Exception):
    """The time the tool gives a step ran out (`_within`)."""


@contextlib.asynccontextmanager
async def _within(seconds: float) -> AsyncIterator[asyncio.Timeout]:
    """`asyncio.timeout` that ends with `Late`: a `TimeoutError` inside it is then always one of the network (the
    system's ETIMEDOUT) and goes on to the caller like its other errors."""
    limit = asyncio.timeout(seconds)
    try:
        async with limit:
            yield limit
    except TimeoutError:
        if limit.expired():
            raise Late from None
        raise


def _reason(text: bytes) -> bytes:
    """A reason string of the RFB protocol."""
    return struct.pack(">I", len(text)) + text


async def admit(viewer: Viewer, password: str) -> None:
    """The tool's own RFB handshake with a local connection (module docstring point 5) under a fresh challenge;
    `Failed` unless the answer is the one-time password, and a wrong answer is told the RFB failure. The security
    result of a right answer follows once the device accepted too."""
    challenge = os.urandom(CHALLENGE_BYTES)
    await challenged(viewer, challenge)
    if not hmac.compare_digest(viewer.answer, vnc_response(password, challenge)):
        viewer.refuse()
        raise Failed("password", "refused")


async def challenged(viewer: Viewer, challenge: bytes) -> None:
    """The RFB handshake with a local connection up to its answer to `challenge` (`viewer.answer`), with VNC
    authentication as the only security type: the viewer of 3.7 and 3.8 chooses it from a list, the one of 3.3 is told
    it (RFC 6143 section 7.1.2 and appendix A). `Failed` when it does not get there."""
    reader, writer = viewer.reader, viewer.writer
    try:
        writer.write(RFB_VERSION)
        await writer.drain()
        viewer.minor = await _client_minor(viewer)
        if viewer.minor == 3:
            writer.write(struct.pack(">I", VNC_AUTH))
        else:
            viewer.step = "security_type"
            writer.write(bytes([1, VNC_AUTH]))
            await writer.drain()
            chosen = (await reader.readexactly(1))[0]
            if chosen != VNC_AUTH:
                viewer.refuse(TYPE_REFUSED)
                raise Failed("security_type", "refused", str(chosen))
        viewer.step = "password"
        writer.write(challenge)
        await writer.drain()
        viewer.answer = await reader.readexactly(CHALLENGE_BYTES)
    except LOCAL_ERRORS:
        raise Failed(viewer.step, "closed") from None


async def _client_minor(viewer: Viewer) -> int:
    """The handshake the viewer's version asks for: 3, 7 or 8. RFC 6143 section 7.1.1 reads every unpublished version
    as 3.3, but a viewer that names a higher one than 3.8 speaks 3.8: macOS Screen Sharing says 3.889. So do other VNC
    servers (LibVNCServer, TigerVNC). Anything that is no version 3 is refused with a reason."""
    raw = b""
    try:
        async with asyncio.timeout(VERSION_SECONDS):
            while len(raw) < len(RFB_VERSION) and b"\n" not in raw:
                chunk = await viewer.reader.read(len(RFB_VERSION) - len(raw))
                if not chunk:
                    raise Failed("version", "closed", _shown(raw))
                raw += chunk
    except TimeoutError:
        raise Failed("version", "timeout", _shown(raw)) from None
    version = PROTOCOL_VERSION.fullmatch(raw)
    if version is None or int(version[1]) != 3:
        viewer.writer.write(b"\0" + _reason(VERSION_REFUSED))  # no security types, and why
        raise Failed("version", "refused", _shown(raw))
    minor = int(version[2])
    return 8 if minor >= 8 else 7 if minor == 7 else 3


def _shown(raw: bytes) -> str | None:
    """What a connection sent as its version, as printable text; None for nothing."""
    return repr(raw.removesuffix(b"\n"))[2:-1] or None


class Viewers:
    """The local connections on a free port of the loopback, until the first one `answer` takes is `chosen`; every
    other one is closed, and once the listening stops no further one is accepted. A connection whose handshake fails
    is told on stderr at once and kept as `failure`; it uses nothing up, the next one is taken as before."""

    def __init__(self, answer: Callable[[Viewer], Awaitable[None]], *, retry_seconds: float = RETRY_SECONDS) -> None:
        self.answer = answer
        self.retry_seconds = retry_seconds
        self.chosen: asyncio.Future[Viewer] = asyncio.get_running_loop().create_future()
        self.waiting: set[Viewer] = set()
        self.server: asyncio.Server
        self.started = False
        """Whether the tool started a viewer itself; without one the person may need the whole time for another try."""
        self.failure: Failed | None = None
        """The failed handshake the result names: the newest, but a `slight` one never hides another."""
        self.deadline = 0.0
        self.limit: asyncio.Timeout | None = None

    async def listen(self) -> int:
        self.server = await asyncio.start_server(self._arrive, HOST, 0)
        return int(self.server.sockets[0].getsockname()[1])

    async def _arrive(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.chosen.done():  # accepted before the listening ended, but its turn comes after `stop`
            await close_writer(writer)
            return
        viewer = Viewer(reader, writer)
        self.waiting.add(viewer)
        self._set_limit()
        failure = None
        try:
            await self.answer(viewer)
        except Failed as failed:
            failure = failed
        finally:
            self.waiting.discard(viewer)
        if not self.chosen.done():
            if failure is None:
                self.failure = None
                self.chosen.set_result(viewer)
                return
            self.note(failure)
            self._set_limit()
        await close_writer(writer)  # a failed handshake, or one viewer per connection

    def note(self, failure: Failed) -> None:
        """Keep a failed handshake for the result and say it on stderr (`_say`)."""
        if self.failure is None or self.failure.slight or not failure.slight:
            self.failure = failure
        received = "" if failure.received is None else f", received {failure.received}"
        _say(f"a viewer connected, but its handshake failed (step {failure.step}, {failure.reason}{received})")

    def unfinished(self, reason: str) -> None:
        """Say every handshake that is still open when the wait ends without a `chosen` connection."""
        if not self.chosen.done():
            for viewer in self.waiting:
                self.note(Failed(viewer.step, reason))

    def _set_limit(self) -> None:
        """How long `join` still waits: to its deadline, but only `retry_seconds` after the tool refused the viewer it
        started, which another try of it would meet again, unless a handshake is open. A connection that closed by
        itself or said no version may have only looked before the real one, so that shortens nothing."""
        if self.limit is None or self.limit.expired():
            return
        when = self.deadline
        if self.started and not self.waiting and self.failure is not None and self.failure.reason == "refused":
            when = min(when, asyncio.get_running_loop().time() + self.retry_seconds)
        self.limit.reschedule(when)

    async def join(self, device: DeviceStream, seconds: float) -> Viewer:
        """The `chosen` connection, while `device` is held (`DeviceStream.hold`); `Late` when none is chosen in time.
        The listening ends with it, and a handshake still open then is named (`unfinished`)."""
        self.deadline = asyncio.get_running_loop().time() + seconds
        try:
            async with _within(seconds) as self.limit:
                self._set_limit()
                return await device.hold(self.chosen)
        except Late:
            self.unfinished("timeout")
            raise
        except Exception:  # the device's stream ended or did not open, or the network failed
            self.unfinished("ended")
            raise
        finally:
            self.limit = None
            self.stop()

    def unopened(self) -> str:
        """Why no connection was chosen in time: one came and failed, or none came."""
        return "not_opened" if self.failure is None else "handshake_failed"

    def stop(self) -> None:
        """End the listening, which `listen` began."""
        self.server.close()
        self.chosen.cancel()  # a connection that answers later is closed
        for other in list(self.waiting):
            other.writer.close()  # a handshake still open ends

    async def close(self) -> None:
        """End everything, also when the tunnel's connection failed before `join`: a handshake still open then is
        named (`unfinished`); the failure itself goes on to the caller."""
        try:
            self.unfinished("ended")
        finally:
            self.stop()
        if not self.chosen.cancelled():
            await close_writer(self.chosen.result().writer)


class DeviceStream:
    """The device's RFB stream inside the tunnel while the person types the password (`hold`) and while the tool
    authenticates to it (`read`, `send`); `splice` takes over afterwards with the same `tunnel` (its record numbers go
    on). The socket is read all the time, so it answers the hub's pings (inside `recv`)."""

    def __init__(self, socket: Socket, tunnel: Tunnel) -> None:
        self.socket = socket
        self.tunnel = tunnel
        self.buffer = b""
        self.receiving: asyncio.Future[bytes | str] | None = None

    def _receiving(self) -> asyncio.Future[bytes | str]:
        """The socket's next message; a receive that `hold` began is finished, never begun twice."""
        if self.receiving is None:
            self.receiving = asyncio.ensure_future(self.socket.recv())
        return self.receiving

    async def _next(self) -> None:
        try:
            chunk = self.tunnel.open(await self._receiving())
        finally:
            self.receiving = None
        if not chunk:
            raise Refused("closed")
        self.buffer += chunk

    async def hold(self, chosen: asyncio.Future[Viewer]) -> Viewer:
        """Read the stream until a connection is `chosen`. The server says only its version before the tool answers
        it, and nothing between its challenge and the answer; a stream that ends, does not open or says more raises that
        reason at once (`Refused`, `SocketClosed`, `TunnelBroken`), so the bridge does not wait for a viewer of a
        device that is gone."""
        while not chosen.done():
            await asyncio.wait((self._receiving(), chosen), return_when=asyncio.FIRST_COMPLETED)
            if self._receiving().done():
                await self._next()
                if len(self.buffer) > len(RFB_VERSION):
                    raise Refused("version")
        return await chosen

    async def read(self, size: int) -> bytes:
        while len(self.buffer) < size:
            await self._next()
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def stop(self) -> None:
        """End a receive that is still open (the bridge ended before it was needed)."""
        if self.receiving is not None:
            self.receiving.cancel()

    async def send(self, data: bytes) -> None:
        await self.socket.send(self.tunnel.seal(data))

    async def ready(self, seconds: float) -> bool:
        """Whether bytes of the stream are there to `read`, waiting up to `seconds` for the socket's next message
        (`Refused` when the stream ended)."""
        if self.buffer:
            return True
        if seconds <= 0:
            return False
        await asyncio.wait((self._receiving(),), timeout=seconds)
        if not self._receiving().done():
            return False
        await self._next()
        return True


async def authenticate(device: DeviceStream, password: str) -> None:
    """The tool's handshake as the client of the device's VNC server with the one-time password (`greet`,
    `accepted`); `Refused` when the server does not take it."""
    if not await accepted(device, vnc_response(password, await greet(device))):
        raise Refused("password")


async def greet(device: DeviceStream) -> bytes:
    """The handshake with the device's VNC server up to its challenge: version 3.8 (a server of 3.8 or later) and VNC
    authentication; `Refused` otherwise."""
    version = PROTOCOL_VERSION.fullmatch(await device.read(len(RFB_VERSION)))
    if version is None or (int(version[1]), int(version[2])) < (3, 8):
        raise Refused("version")
    await device.send(RFB_VERSION)
    types = await device.read((await device.read(1))[0])
    if VNC_AUTH not in types:
        raise Refused("security_type")
    await device.send(bytes([VNC_AUTH]))
    return await device.read(CHALLENGE_BYTES)


async def accepted(device: DeviceStream, response: bytes) -> bool:
    """Whether the device's VNC server takes `response` as the answer to its challenge."""
    await device.send(response)
    return await device.read(len(ACCEPTED)) == ACCEPTED


def open_viewer(port: int, password: str | None = None, *, platform: str = sys.platform) -> str | None:
    """Start the person's VNC viewer on the local end; which one (None: none started). With `password` the viewer gets
    it from the tool and connects by itself (module docstring point 4); without it (the web's button, `hand_over`) the
    viewer asks the person."""
    if platform == "darwin":
        if password is None:
            subprocess.Popen(["open", f"vnc://{HOST}:{port}"])
            return "screen_sharing"
        return "screen_sharing" if _screen_sharing(port, password) else None
    viewer = shutil.which("vncviewer")
    if viewer is None:
        return None
    if password is None:
        subprocess.Popen([viewer, f"{HOST}::{port}"])
        return "vncviewer"
    read, write = os.pipe()
    try:
        try:
            os.write(write, password_file(password))
        finally:
            os.close(write)
        subprocess.Popen([viewer, "-passwd", f"/dev/fd/{read}", f"{HOST}::{port}"], pass_fds=(read,))
    finally:
        os.close(read)
    return "vncviewer"


def _screen_sharing(port: int, password: str) -> bool:
    """Open Screen Sharing connected: macOS opens the address with the password, which the script on stdin names, so no
    argument of a program holds it. False when macOS did not take the address."""
    script = f'open location "vnc://:{password}@{HOST}:{port}"\n'
    try:
        done = subprocess.run(
            ["osascript", "-"],
            input=script,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=VIEWER_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _tell(port: int, password: str, viewer: str | None) -> None:
    if viewer is None:
        _say(f"VNC on {HOST}:{port}, one-time password {password}")
        return
    _say(f"the screen opens in the viewer ({viewer}, {HOST}:{port})")


async def _paired(socket: Socket, pair_seconds: float) -> bool:
    """Whether the hub pairs the device in time: its pairing message, not the end of the socket or another message."""
    try:
        async with _within(pair_seconds):
            return await socket.recv() == PAIRED
    except (Late, SocketClosed):
        return False


async def bridge(
    url: str,
    headers: Mapping[str, str],
    key: bytes,
    request_id: str,
    password: str,
    *,
    opener: Opener,
    connect: Connect = websocket_connect,
    accept_seconds: float = ACCEPT_SECONDS,
    pair_seconds: float = PAIR_SECONDS,
    retry_seconds: float = RETRY_SECONDS,
    trace: Trace | None = None,
) -> tuple[str, Failed | None]:
    """Listen on the loopback, open the viewer, join the hub's tunnel at once (the device waits there while the viewer
    starts) and join the connection that answers the one-time password with it (module docstring point
    5). Why it ended locally: `unpaired` (the device did not join), `not_opened` (nothing connected in time),
    `handshake_failed` (something connected, but no connection answered the password), `refused` (the device's VNC
    server did not accept the tool's handshake, or its stream ended or did not open before or during it), or the end of
    `splice`; with it the failed handshake of a local connection (`Viewers.failure`) when none was joined. `trace`
    notes the messages of the joined connection (`agent_platform.vnctrace`)."""
    viewers = Viewers(lambda viewer: admit(viewer, password), retry_seconds=retry_seconds)
    port = await viewers.listen()
    try:
        started = opener(port)
        viewers.started = started is not None
        _tell(port, password, started)
        async with connect(url, dict(headers)) as socket:
            if not await _paired(socket, pair_seconds):
                viewers.unfinished("ended")
                viewers.stop()
                return "unpaired", viewers.failure
            device = DeviceStream(socket, Tunnel(key, request_id, CLIENT))
            try:
                try:
                    viewer = await viewers.join(device, accept_seconds)
                except Late:
                    return viewers.unopened(), viewers.failure
                except (Refused, SocketClosed, TunnelBroken):
                    return "refused", viewers.failure  # the device's stream ended or did not open before an answer
                try:
                    async with _within(pair_seconds):
                        await authenticate(device, password)
                except (Refused, SocketClosed, TunnelBroken, Late):
                    viewer.refuse(UNREACHABLE)  # the viewer's answer was right; the device's screen is the cause
                    return "refused", None
                return await _spliced(viewer, device, trace), None
            finally:
                device.stop()
    finally:
        await viewers.close()


async def hand_over(
    url: str,
    headers: Mapping[str, str],
    key: bytes,
    request_id: str,
    *,
    opener: Opener,
    connect: Connect = websocket_connect,
    accept_seconds: float = ACCEPT_SECONDS,
    pair_seconds: float = HAND_OVER_PAIR_SECONDS,
    retry_seconds: float = RETRY_SECONDS,
) -> tuple[str, Failed | None]:
    """The bridge of the web's button (`agent_platform.screenlink`), which does not know the one-time password: it
    joins the hub's tunnel first and starts the viewer only when the device's VNC server sent its challenge; every
    local connection gets that same challenge, and the first answer goes to the device, whose server alone decides it.
    Why it ended: `password` (the device's server refused the answer; the viewer is told so, and the person presses
    the button again), else as `bridge`. A refused upgrade raises `wsclient.HandshakeFailed`."""
    async with connect(url, dict(headers)) as socket:
        if not await _paired(socket, pair_seconds):
            return "unpaired", None
        device = DeviceStream(socket, Tunnel(key, request_id, CLIENT))
        try:
            try:
                async with _within(pair_seconds):
                    challenge = await greet(device)
            except (Refused, SocketClosed, TunnelBroken, Late):
                return "refused", None
            viewers = Viewers(lambda viewer: challenged(viewer, challenge), retry_seconds=retry_seconds)
            return await _answered(device, viewers, opener, accept_seconds, pair_seconds)
        finally:
            device.stop()


async def _answered(
    device: DeviceStream, viewers: Viewers, opener: Opener, accept_seconds: float, pair_seconds: float
) -> tuple[str, Failed | None]:
    """The viewer's part of `hand_over`: start it, give the device its answer to the challenge and join the two."""
    port = await viewers.listen()
    try:
        viewers.started = opener(port) is not None
        try:
            viewer = await viewers.join(device, accept_seconds)
        except Late:
            return viewers.unopened(), viewers.failure
        except (Refused, SocketClosed, TunnelBroken):
            return "refused", viewers.failure
        try:
            async with _within(pair_seconds):
                taken = await accepted(device, viewer.answer)
        except (Refused, SocketClosed, TunnelBroken, Late):
            viewer.refuse(UNREACHABLE)
            return "refused", None
        if not taken:
            failure = Failed("password", "refused")
            viewers.note(failure)
            viewer.refuse()
            return "password", failure
        return await _spliced(viewer, device), None
    finally:
        await viewers.close()


async def _spliced(viewer: Viewer, device: DeviceStream, trace: Trace | None = None) -> str:
    """Accept the viewer and join it with the device until one side ends (`splice`), with `trace` its messages noted."""
    viewer.writer.write(ACCEPTED + device.buffer)
    if trace is None:
        return await splice(viewer.reader, viewer.writer, device.socket, device.tunnel)
    reader, writer = trace.join(viewer.reader, viewer.writer, device.buffer)
    local = "broken"
    try:
        local = await splice(reader, writer, device.socket, device.tunnel)
        return local
    finally:
        trace.end(local)


async def join(
    url: str,
    headers: Mapping[str, str],
    tunnel: Tunnel,
    started: Callable[[int], object],
    accept: Callable[[object], str | None],
    *,
    mismatch: str = "unpaired",
    connect: Connect = websocket_connect,
    accept_seconds: float = ACCEPT_SECONDS,
    pair_seconds: float = PAIR_SECONDS,
) -> tuple[str, str | None]:
    """The local end of a device tunnel whose client proves itself to the device (the person's `ssh` in
    `agent_platform.terminal`; the VNC viewer first answers the one-time password in `bridge`): listen on the loopback,
    name the port (`started`), take its first connection only and join it with the hub's tunnel once `accept` takes the
    hub's pairing message. Why it ended locally and what `accept` named: `not_opened` (nothing connected in time),
    `unpaired` (no pairing in time), `mismatch` (a pairing `accept` refuses) or the end of `splice`."""
    accepted: asyncio.Queue[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = asyncio.Queue()
    taken: list[bool] = []

    async def arrive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if accepted.empty() and not taken:
            accepted.put_nowait((reader, writer))
            return
        await close_writer(writer)  # one local connection per tunnel

    server = await asyncio.start_server(arrive, HOST, 0)
    started(int(server.sockets[0].getsockname()[1]))
    try:
        reader, writer = await asyncio.wait_for(accepted.get(), accept_seconds)
    except TimeoutError:
        return "not_opened", None
    finally:
        server.close()
    taken.append(True)
    try:
        async with connect(url, dict(headers)) as socket:
            try:
                message = await asyncio.wait_for(socket.recv(), pair_seconds)
            except TimeoutError:
                return "unpaired", None
            granted = accept(message)
            if granted is None:
                return mismatch, None
            return await splice(reader, writer, socket, tunnel), granted
    finally:
        await close_writer(writer)


def request(
    account: Account, device: str, keys: Keys, kind: str, target: str, *, org: str | None = None
) -> dict[str, Any]:
    """Send `vnc.open {kind, id}` to the device (slot = the target); `org`: the login of that organization's
    subscription (ADR-1892), which the request names (`owner`, `org_id`), so the device of its key serves it."""
    body: dict[str, Any] = {"kind": kind, "id": target}
    if org is not None:
        body["owner"] = org
    return submit(account, (device, keys), KIND, body, slot=target, org=org)


def connect_offered(
    account: Account,
    prepared: dict[str, Any],
    offered: dict[str, Any],
    *,
    opener: Callable[..., str | None],
    connect: Connect,
    trace: Trace | None = None,
) -> tuple[str, Failed | None]:
    """Bridge the offered connection (step `vnc`) and return why it ended locally (`bridge`); `opener` is `open_viewer`
    or its double and gets the one-time password. `device_request_failed` `not_joined` when the hub took the tool's end
    at no try (`hubend.steady`): `hub_status` is its last answer (0: none), `failure` the device's own word for the end
    of the request (`waiting` without one)."""
    path = f"/v1/vnc/{segment(prepared['id'])}"
    connect = steady(lambda: account.upgrade(path), connect)
    url, headers = account.upgrade(path)
    key, password = b64u_decode(offered["key"], 32), offered["password"]
    start = partial(opener, password=password)
    try:
        return asyncio.run(
            bridge(url, headers, key, prepared["id"], password, opener=start, connect=connect, trace=trace)
        )
    except Unjoined as error:
        ended = wait(account, prepared, REASON_SECONDS, FINAL)  # the device's word, when it ended the request itself
        raise PlatformError(
            "device_request_failed",
            reason=NOT_JOINED,
            failure=str(ended.get("reason") or ended.get("code") or "waiting"),
            hub_status=error.status,
            request_id=prepared["id"],
        ) from None


def tunnel_connect() -> Connect:
    """What opens the tunnel's WebSocket for this command: the session's relay in session mode
    (`agent_platform.relaystream`, ADR-5546), else the tool's own connection to the hub."""
    return relaystream.connect if relay.relay_path() is not None else websocket_connect


def _unviewed(socket: object, failure: str) -> PlatformError:
    """Why a screen the tool looks at itself ended before its end: the relay of a session says when the hub was not
    reached (`hub_unreachable`, nobody refused); every other end is the device's (`device_request_failed`)."""
    if getattr(socket, "reason", None) in ("unreachable", "lost"):
        return PlatformError("hub_unreachable", reason="vnc_tunnel")
    return PlatformError("device_request_failed", failure=failure)


async def viewed(
    url: str,
    headers: Mapping[str, str],
    key: bytes,
    request_id: str,
    password: str,
    *,
    view: View,
    connect: Connect,
    pair_seconds: float = PAIR_SECONDS,
) -> tuple[dict[str, Any], bytes | None]:
    """The tool as the viewer of an offered screen (module docstring point 9; `agent_platform.vncview`): join the
    hub's tunnel, authenticate to the device's VNC server, do what `view` names and close. A hub that refused the
    tunnel's end is `hub_refused` with its `status`; a hub or a relay that was not reached is `hub_unreachable`; a
    device that did not join (`unpaired`) or whose screen ended (`screen_ended`) is `device_request_failed`."""
    try:
        async with connect(url, dict(headers)) as socket:
            if not await _paired(socket, pair_seconds):
                raise _unviewed(socket, "unpaired")
            device = DeviceStream(socket, Tunnel(key, request_id, CLIENT))
            try:
                async with _within(pair_seconds):
                    await authenticate(device, password)
                return await vncview.look(device, view)
            except (Refused, SocketClosed, TunnelBroken, Late, vncview.Ended, TimeoutError):
                raise _unviewed(socket, "screen_ended") from None
            finally:
                device.stop()
    except HandshakeFailed as refused:
        raise PlatformError("hub_refused", reason="vnc_tunnel", status=refused.status) from None
    except (OSError, TimeoutError):
        raise PlatformError("hub_unreachable", reason="vnc_tunnel") from None


def view_offered(
    account: Account, prepared: dict[str, Any], offered: dict[str, Any], view: View, connect: Connect
) -> dict[str, Any]:
    """Look at the offered connection (step `vnc`) without a viewer (`viewed`) and write its picture to the view's
    file."""
    url, headers = account.upgrade(f"/v1/vnc/{segment(prepared['id'])}", relayed=True)
    key, password = b64u_decode(offered["key"], 32), offered["password"]
    found, data = asyncio.run(viewed(url, headers, key, prepared["id"], password, view=view, connect=connect))
    return vncview.written(found, data, view)


def take_over(
    account: Account,
    kind: str,
    target: str,
    device: str,
    keys: Keys,
    *,
    seconds: int = DEFAULT_WAIT_S,
    opener: Callable[..., str | None] | None = None,
    connect: Connect | None = None,
    org: str | None = None,
    trace: Trace | None = None,
    view: View | None = None,
) -> dict[str, Any]:
    """`screen_of`; once more with a new request when the hub did not take the tool's end of the first one
    (`not_joined`), for example because the device had ended that request."""
    asked = partial(screen_of, seconds=seconds, opener=opener, connect=connect, org=org, trace=trace, view=view)
    try:
        return asked(account, kind, target, device, keys)
    except PlatformError as error:
        if error.fields.get("reason") != NOT_JOINED:
            raise
    _say("the screen could not be joined; asking for it once more")
    return asked(account, kind, target, device, keys)


def screen_of(
    account: Account,
    kind: str,
    target: str,
    device: str,
    keys: Keys,
    *,
    seconds: int = DEFAULT_WAIT_S,
    opener: Callable[..., str | None] | None = None,
    connect: Connect | None = None,
    org: str | None = None,
    trace: Trace | None = None,
    view: View | None = None,
) -> dict[str, Any]:
    """Ask the device for the screen, bridge it until it ends and read the device's reason (module docstring); `org`:
    the login of that organization's subscription (`request`); `trace`: as in `bridge`; `view`: the tool looks at
    the screen itself instead (`viewed`). A device answers
    `forbidden` only while its runner is older than ADR-106 section 3b and gives no agent a screen: `no_device`
    `device_outdated`."""
    prepared = request(account, device, keys, kind, target, org=org)
    found = wait(account, prepared, seconds, STEPS)
    if found == {"step": "failed", "code": "forbidden"}:
        raise PlatformError("no_device", reason="device_outdated", request_id=prepared["id"])
    if found["step"] != "vnc":
        return finish(prepared, found)
    joined = connect or tunnel_connect()
    if view is not None:
        seen = {"local": "viewed", "screen": view_offered(account, prepared, found, view, joined)}
    else:
        local, failure = connect_offered(
            account, prepared, found, opener=opener or open_viewer, connect=joined, trace=trace
        )
        seen = local_end(local, failure)
    after = wait(account, prepared, seconds, FINAL)
    # without a final response in time the newest one is still the offer, whose key and password are no result
    ended = finish(prepared, after if after["step"] in FINAL else {"step": "waiting"})
    return {**ended, "kind": kind, "id": target, **seen}


def join_opened(
    account: Account,
    request: str,
    *,
    seconds: int = DEFAULT_WAIT_S,
    opener: Callable[..., str | None] | None = None,
    connect: Connect | None = None,
    trace: Trace | None = None,
    view: View | None = None,
) -> dict[str, Any]:
    """`vnc --join REQUEST` (module docstring point 8): ask the device of the screen the person opened for its key with
    the follow-up `{join: true}` and bridge it like a screen the tool asked for itself, or look at it (`view`). The
    device's final response goes to the person who opened the screen, so the result names the local end only."""
    root = resume(account, request, (KIND,))
    asked = submit(account, (str(root["device"]), root["keys"]), KIND, {"join": True}, follows=str(root["id"]))
    found = wait(account, asked, seconds, STEPS)
    if found["step"] != "vnc":
        return finish(asked, found)
    joined = connect or tunnel_connect()
    if view is not None:
        seen = {"local": "viewed", "screen": view_offered(account, root, found, view, joined)}
    else:
        local, failure = connect_offered(
            account, root, found, opener=opener or open_viewer, connect=joined, trace=trace
        )
        seen = local_end(local, failure)
    return {"request_id": root["id"], "device_id": root["device"], "step": "joined", **seen}


def screen_pass(account: Account, request: str) -> dict[str, Any]:
    """`vnc --pass REQUEST` (module docstring point 8): the one-time pass to the screen the person opened, as the
    person's web page takes it. The pass is the result the agent asked for and stands nowhere else."""
    request = uuid_argument(request)
    answer = account.call("POST", f"/v1/vnc/{segment(request)}/passes", {})
    return {"request_id": request, "pass": answer.get("pass"), "expires_in": answer.get("expires_in")}


def local_end(local: str, failure: Failed | None) -> dict[str, Any]:
    """How the local end is named in a result: `local`, and `handshake` when a viewer connected and failed."""
    return {"local": local} if failure is None else {"local": local, "handshake": failure.result()}


def _session_device(account: Account, session: str) -> str:
    device = session_row(account, session)["session"].get("device_id")
    if not isinstance(device, str):
        raise PlatformError("no_device", reason="session_not_running")
    return device


def _open_browser_session(account: Account, task: str) -> str:
    for row in browser.browsers(account, None, task)["browsers"]:
        if row.get("state") in ("open", "restarted", "starting"):
            return str(row["session_id"])
    raise PlatformError("device_request_failed", failure="no_screen")


def one_target(args: Any) -> str:
    """The one option that names the screen; `vnc_target` for none or several."""
    given = [name for name in (*TARGETS, *OPENED) if getattr(args, name, None) is not None]
    if len(given) != 1:
        raise PlatformError("invalid_argument", reason="vnc_target")
    return given[0]


def target_of(account: Account, args: Any) -> tuple[str, str, str, str | None]:
    """`(kind, id, device, org)` of the options (module docstring point 2): `org` the organization whose
    subscription's login it is (ADR-1892, the hub names it with the request: `devicereq.resume`), else None."""
    one_target(args)
    if args.login is not None:
        prepared = resume(account, args.login, LOGIN_KINDS)
        return "login", str(prepared["id"]), str(prepared["device"]), prepared.get("org")
    if getattr(args, "mac", None) is not None:
        session = uuid_argument(args.mac)
        return "mac", session, _session_device(account, session), None
    session = uuid_argument(args.session) if args.session is not None else _open_browser_session(account, args.task)
    return "session", session, _session_device(account, session), None


def command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`agent-platform vnc` (module docstring); the login of an organization's subscription goes to the device of the
    organization's key, as its login did (ADR-1892)."""
    if not 1 <= args.wait <= 600:
        raise PlatformError("invalid_argument")
    path = getattr(args, "trace", None)
    chosen = one_target(args)
    view = view_of(args)
    if chosen == "screen_pass":
        if path is not None or view is not None:
            raise PlatformError("invalid_argument", reason="vnc_target")
        return screen_pass(account, args.screen_pass)
    if view is not None and path is not None:
        raise PlatformError("invalid_argument", reason="vnc_view")  # the trace is of a person's viewer
    if view is None and relay.relay_path() is not None:
        raise PlatformError("invalid_argument", reason="vnc_view")  # a session has no viewer of a person to start
    if chosen == "join":
        run: Callable[[Trace | None], dict[str, Any]] = partial(_joined, account, args.join, args.wait, view=view)
    else:
        kind, target, device, org = target_of(account, args)
        keys = device_keys(account, device) if org is None else org_device_keys(account, org, device)
        if keys is None:
            raise PlatformError("no_device", reason="device_not_assigned")
        run = partial(_taken, account, (kind, target, device, org), keys, args.wait, view=view)
    if path is None:
        return run(None)
    descriptor = create(path)
    try:
        traced = run(Trace(descriptor))
    finally:
        os.close(descriptor)
    return {**traced, "trace": path}


def view_of(args: Any) -> View | None:
    """What the command does on the screen itself (`--output` and the events, module docstring point 9); None for a
    command that opens the viewer of a person. Checked before any screen is asked for."""
    events = tuple(getattr(args, "events", None) or ())
    output = getattr(args, "output", None)
    if not events and output is None:
        return None
    return View(vncview.checked(events), output)


class _Event(argparse.Action):
    """An option that is one event on the screen: kept with the others in the order of the command line. The kind is
    the option's own name (`option_strings`), however the command line abbreviated it."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option: str | None = None
    ) -> None:
        events = list(getattr(namespace, "events", None) or [])
        events.append(vncview.Event(self.option_strings[0].lstrip("-"), str(values)))
        namespace.events = events


def _joined(account: Account, request: str, seconds: int, trace: Trace | None, *, view: View | None) -> dict[str, Any]:
    return join_opened(account, request, seconds=seconds, trace=trace, view=view)


def _taken(
    account: Account,
    found: tuple[str, str, str, str | None],
    keys: Keys,
    seconds: int,
    trace: Trace | None,
    *,
    view: View | None,
) -> dict[str, Any]:
    kind, target, device, org = found
    return take_over(account, kind, target, device, keys, seconds=seconds, org=org, trace=trace, view=view)


def register(tree: Tree) -> None:
    group = tree.commands
    sub = tree.command(
        group,
        "vnc",
        command,
        "open the screen of a sandbox for your user when a person is needed: the native VNC viewer on this computer, "
        "connected; nothing to click or type first",
        example="agent-platform vnc --session <session_id>",
        words="vnc bildschirm fernsteuerung bildschirmfreigabe eingreifen captcha prüfung mensch übernehmen screen "
        "sharing remote control take over human check",
        then="agent-platform subscriptions check --request <request_id>",
    )
    sub.add_argument("--login", help="the login request whose check for humans waits")
    sub.add_argument("--session", help="the session whose platform browser is open")
    sub.add_argument("--task", help="the newest open platform browser of this task's sessions")
    sub.add_argument("--mac", help="a session whose dedicated Mac's screen to take over (ADR-325)")
    sub.add_argument(
        "--join",
        metavar="REQUEST",
        help="the screen your user opened (its vnc.open request): join it as your user's agent with full access",
    )
    sub.add_argument(
        "--pass",
        dest="screen_pass",
        metavar="REQUEST",
        help="the one-time pass to the screen your user opened, as the result; needs full access",
    )
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the device (1-600)")
    sub.add_argument(
        "--trace",
        metavar="FILE",
        help="for a diagnosis: write type, size and time of every message of the connection to FILE, never its content",
    )
    sub.add_argument(
        "--output",
        metavar="FILE",
        help="open no viewer: look at the screen yourself and write its picture to this PNG file (after the events)",
    )
    events = (
        ("--key", "KEY", "press a key: Return, Tab, Escape, F5, one character, or several held together (ctrl+a)"),
        ("--type", "TEXT", "type a text, character by character"),
        ("--click", "X,Y[,BUTTON]", "click at a point in pixels (left, middle or right button)"),
        ("--move", "X,Y", "move the pointer to a point in pixels"),
        ("--scroll", "X,Y,DIRECTION", "turn the wheel up or down at a point in pixels"),
        ("--pause", "SECONDS", "wait before the next event (at most 30)"),
    )
    for option, metavar, text in events:
        sub.add_argument(
            option,
            action=_Event,
            metavar=metavar,
            dest="events",
            help=f"{text}; events act in the order given, without a viewer",
        )
