"""The screen of a sandbox by VNC when a process needs a human (ADR-106; rule E-39 of the client: "ich
will keinen link, ich will dass du alles erledigst und wenn ich eingreifen muss dann gibst du mir kurz vnc").

`agent-platform vnc (--login REQUEST | --session ID | --task ID | --mac SESSION) [--wait S]`:

1. The agent of a person opens the screen for its user (ADR-106 section 3b, the owner's decision of 2026-12-27): after
   the command the screen stands in front of the person, connected. The person does nothing before that. The tool signs
   as itself; the device and the hub admit the request of an active agent of the user for that user's own targets only,
   and the tunnel only to the agent that sent the request. An agent paired to a platform session opens none: it runs on
   no computer of the person.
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
5. Every local connection first runs the RFB handshake with the tool itself (`admit`: RFB 3.8, VNC authentication
   with a fresh challenge of the tool); a connection that does not answer the one-time password is refused and
   closed, and the listener waits on. The tool opens the hub's tunnel at once (`GET /v1/vnc/{request}`, signed; the
   records are encrypted with the key of step 3, `agent_runner.vnc.tunnel`), so the device is paired while the viewer
   starts; the tool reads the tunnel meanwhile, so its socket answers the hub's pings, and a device stream
   that ends or does not open meanwhile ends the bridge at once (`refused`). The first connection that answers the
   password is joined with the tunnel: the tool authenticates to the device's VNC server with the same password
   (`authenticate`) and only then tells the viewer that it was accepted; no further local connection is accepted. The
   command returns when the connection ends: the check passed (`ended`), idle, closed by the viewer, or the request's
   time ran out; the result names the device's reason, or the step `waiting` when the device sent none in time.

`take_over` is the same for a login the tool follows itself (`subscriptions add|login --vnc`): when the device answers
`needs_human` with `vnc_available`, the tool opens the connection on its own and then follows the login again.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from typing import Any

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes

from agent_platform import browser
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
from agent_platform.sessions import session_row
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
PAIRED = '{"type":"paired"}'
RFB_VERSION = b"RFB 003.008\n"
SERVER_VERSION = re.compile(rb"RFB (\d{3})\.(\d{3})\n")
VNC_AUTH = 2
CHALLENGE_BYTES = 16
ACCEPTED = struct.pack(">I", 0)
REFUSED = b"password refused"
UNREACHABLE = b"screen not reachable"
"""The reasons of the RFB failure result: the viewer's answer was wrong, or the device's screen did not accept the
tool's handshake after the viewer's answer was right."""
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


async def admit(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, password: str) -> bool:
    """The tool's own RFB handshake with a local connection (module docstring point 5): version 3.8, the single
    security type VNC authentication and a fresh challenge. True when the answer is the one-time password; a wrong
    answer is told the RFB failure. The security result of a right answer follows once the device accepted too."""
    challenge = os.urandom(CHALLENGE_BYTES)
    answer = await challenged(reader, writer, challenge)
    if answer is None:
        return False
    if hmac.compare_digest(answer, vnc_response(password, challenge)):
        return True
    refuse(writer)
    return False


async def challenged(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, challenge: bytes) -> bytes | None:
    """The answer of a local connection to `challenge` in the RFB handshake (version 3.8, the single security type VNC
    authentication); None when it speaks another version or chooses another type."""
    writer.write(RFB_VERSION)
    await writer.drain()
    if await reader.readexactly(len(RFB_VERSION)) != RFB_VERSION:
        return None
    writer.write(bytes([1, VNC_AUTH]))
    await writer.drain()
    if await reader.readexactly(1) != bytes([VNC_AUTH]):
        return None
    writer.write(challenge)
    await writer.drain()
    return await reader.readexactly(CHALLENGE_BYTES)


def refuse(writer: asyncio.StreamWriter, reason: bytes = REFUSED) -> None:
    """The RFB 3.8 security result "failed" with its reason; the connection is closed afterwards."""
    writer.write(struct.pack(">II", 1, len(reason)) + reason)


Chosen = tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]
"""The local connection that is joined, with its answer to the challenge (empty where the tool checked it itself)."""


class Viewers:
    """The local connections on a free port of the loopback, until the first one `answer` takes is `chosen`; every
    other one is closed, and once the listening stops no further one is accepted."""

    def __init__(self, answer: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[bytes | None]]) -> None:
        self.answer = answer
        self.chosen: asyncio.Future[Chosen] = asyncio.get_running_loop().create_future()
        self.waiting: set[asyncio.StreamWriter] = set()
        self.server: asyncio.Server | None = None

    async def listen(self) -> int:
        self.server = await asyncio.start_server(self._arrive, HOST, 0)
        return int(self.server.sockets[0].getsockname()[1])

    async def _arrive(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.waiting.add(writer)
        try:
            taken = await self.answer(reader, writer)
        except LOCAL_ERRORS:
            taken = None
        finally:
            self.waiting.discard(writer)
        if taken is not None and not self.chosen.done():
            self.chosen.set_result((reader, writer, taken))
            return
        await close_writer(writer)  # a wrong answer, or one viewer per connection

    def stop(self) -> None:
        if self.server is not None:
            self.server.close()
        self.chosen.cancel()  # a connection that answers later is closed
        for other in list(self.waiting):
            other.close()  # a handshake still open ends

    async def close(self) -> None:
        self.stop()
        if not self.chosen.cancelled():
            await close_writer(self.chosen.result()[1])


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

    async def hold(self, chosen: asyncio.Future[Chosen]) -> Chosen:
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


async def authenticate(device: DeviceStream, password: str) -> None:
    """The tool's handshake as the client of the device's VNC server with the one-time password (`greet`,
    `accepted`); `Refused` when the server does not take it."""
    if not await accepted(device, vnc_response(password, await greet(device))):
        raise Refused("password")


async def greet(device: DeviceStream) -> bytes:
    """The handshake with the device's VNC server up to its challenge: version 3.8 (a server of 3.8 or later) and VNC
    authentication; `Refused` otherwise."""
    version = SERVER_VERSION.fullmatch(await device.read(len(RFB_VERSION)))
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
        print(f"agent-platform: VNC on {HOST}:{port}, one-time password {password}", file=sys.stderr)
        return
    print(f"agent-platform: the screen opens in the viewer ({viewer}, {HOST}:{port})", file=sys.stderr)


async def _paired(socket: Socket, pair_seconds: float) -> bool:
    """Whether the hub pairs the device in time: its pairing message, not the end of the socket or another message."""
    try:
        return await asyncio.wait_for(socket.recv(), pair_seconds) == PAIRED
    except (TimeoutError, SocketClosed):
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
) -> str:
    """Listen on the loopback, open the viewer, join the hub's tunnel at once (the device waits there while the viewer
    starts) and join the connection that answers the one-time password with it (module docstring point
    5); why it ended locally: `unpaired` (the device did not join), `not_opened` (no connection answered the password
    in time), `refused` (the device's VNC server did not accept the tool's handshake, or its stream ended or did not
    open before or during it), or the end of `splice`."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes | None:
        return b"" if await admit(reader, writer, password) else None

    viewers = Viewers(answer)
    port = await viewers.listen()
    try:
        _tell(port, password, opener(port))
        async with connect(url, dict(headers)) as socket:
            if not await _paired(socket, pair_seconds):
                return "unpaired"
            device = DeviceStream(socket, Tunnel(key, request_id, CLIENT))
            try:
                try:
                    reader, writer, _answer = await asyncio.wait_for(device.hold(viewers.chosen), accept_seconds)
                except TimeoutError:
                    return "not_opened"
                except (Refused, SocketClosed, TunnelBroken):
                    return "refused"  # the device's stream ended or did not open before a viewer answered
                finally:
                    viewers.stop()
                try:
                    await asyncio.wait_for(authenticate(device, password), pair_seconds)
                except (Refused, SocketClosed, TunnelBroken, TimeoutError):
                    refuse(writer, UNREACHABLE)  # the viewer's answer was right; the device's screen is the cause
                    return "refused"
                writer.write(ACCEPTED + device.buffer)
                return await splice(reader, writer, socket, device.tunnel)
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
) -> str:
    """The bridge of the web's button (`agent_platform.screenlink`), which does not know the one-time password: it
    joins the hub's tunnel first and starts the viewer only when the device's VNC server sent its challenge; every
    local connection gets that same challenge, and the first answer goes to the device, whose server alone decides it.
    Why it ended: `password` (the device's server refused the answer; the viewer is told so, and the person presses
    the button again), else as `bridge`. A refused upgrade raises `wsclient.HandshakeFailed`."""
    async with connect(url, dict(headers)) as socket:
        if not await _paired(socket, pair_seconds):
            return "unpaired"
        device = DeviceStream(socket, Tunnel(key, request_id, CLIENT))
        try:
            try:
                challenge = await asyncio.wait_for(greet(device), pair_seconds)
            except (Refused, SocketClosed, TunnelBroken, TimeoutError):
                return "refused"
            return await _answered(device, challenge, opener, accept_seconds, pair_seconds)
        finally:
            device.stop()


async def _answered(
    device: DeviceStream, challenge: bytes, opener: Opener, accept_seconds: float, pair_seconds: float
) -> str:
    """The viewer's part of `hand_over`: start it, give the device its answer to `challenge` and join the two."""
    viewers = Viewers(lambda reader, writer: challenged(reader, writer, challenge))
    port = await viewers.listen()
    try:
        opener(port)
        try:
            reader, writer, response = await asyncio.wait_for(device.hold(viewers.chosen), accept_seconds)
        except TimeoutError:
            return "not_opened"
        except (Refused, SocketClosed, TunnelBroken):
            return "refused"
        finally:
            viewers.stop()
        try:
            taken = await asyncio.wait_for(accepted(device, response), pair_seconds)
        except (Refused, SocketClosed, TunnelBroken, TimeoutError):
            refuse(writer, UNREACHABLE)
            return "refused"
        if not taken:
            refuse(writer)
            return "password"
        writer.write(ACCEPTED + device.buffer)
        return await splice(reader, writer, device.socket, device.tunnel)
    finally:
        await viewers.close()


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
) -> str:
    """Bridge the offered connection (step `vnc`) and return the local reason; `opener` is `open_viewer` or its double
    and gets the one-time password."""
    url, headers = account.upgrade(f"/v1/vnc/{segment(prepared['id'])}")
    key, password = b64u_decode(offered["key"], 32), offered["password"]
    start = partial(opener, password=password)
    return asyncio.run(bridge(url, headers, key, prepared["id"], password, opener=start, connect=connect))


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
) -> dict[str, Any]:
    """Ask the device for the screen, bridge it until it ends and read the device's reason (module docstring); `org`:
    the login of that organization's subscription (`request`). A device answers `forbidden` only while its runner is
    older than ADR-106 section 3b and gives no agent a screen: `no_device` `device_outdated`."""
    prepared = request(account, device, keys, kind, target, org=org)
    found = wait(account, prepared, seconds, STEPS)
    if found == {"step": "failed", "code": "forbidden"}:
        raise PlatformError("no_device", reason="device_outdated", request_id=prepared["id"])
    if found["step"] != "vnc":
        return finish(prepared, found)
    joined = connect or websocket_connect
    local = connect_offered(account, prepared, found, opener=opener or open_viewer, connect=joined)
    after = wait(account, prepared, seconds, FINAL)
    # without a final response in time the newest one is still the offer, whose key and password are no result
    ended = finish(prepared, after if after["step"] in FINAL else {"step": "waiting"})
    return {**ended, "kind": kind, "id": target, "local": local}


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
    given = [name for name in ("login", "session", "task", "mac") if getattr(args, name, None) is not None]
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
    kind, target, device, org = target_of(account, args)
    keys = device_keys(account, device) if org is None else org_device_keys(account, org, device)
    if keys is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    return take_over(account, kind, target, device, keys, seconds=args.wait, org=org)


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
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the device (1-600)")
