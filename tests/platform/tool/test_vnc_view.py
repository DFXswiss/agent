"""The screen without a display, and its tunnel through the session's relay (ADR-5546): `agent-platform vnc ...
--output FILE [events]` of the hosted orchestrator's tool.

The guest's `orch.sock`, the runner and the hub's tunnel are played by `Relay`: a unix socket that answers the ops
`stream.open`, `stream.send` and `stream.recv` and has the device's VNC server (`Server`, RFB 3.8 inside the tunnel of
`agent_runner.vnc.tunnel`) behind it. So the tool's whole path runs: the signed upgrade through the relay, the pairing,
the authentication with the one-time password, the events in order and the picture as a PNG file. How an open that
fails is told is the second half: a refusal of the hub is `hub_refused` with its status, a hub, runner or relay that
was not reached is `hub_unreachable` and never a refusal, a device that ended is `device_request_failed`."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import shutil
import socketserver
import struct
import tempfile
import threading
import zlib
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import cli, relay, relaystream, vnc, vncview
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient
from agent_platform.vnc import vnc_response
from agent_platform.vncview import Event, View
from agent_platform.wsclient import HandshakeFailed
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.vnc.tunnel import DEVICE, SocketClosed, Tunnel, new_key

PASSWORD = "Ab3dEf7h"
KEY = new_key()
OFFER = {"step": "vnc", "key": b64u_encode(KEY), "password": PASSWORD, "idle_seconds": 120}
WIDTH, HEIGHT = 4, 3
BLUE, RED = bytes([255, 0, 0, 0]), bytes([0, 0, 255, 0])
"""Two pixels as the client asks for them: blue, green, red and one unused byte."""
HEADERS = {"Agent-Key": "agent.test", "Agent-Time": "1", "Agent-Signature": "s"}


class Server:
    """The device's VNC server inside the tunnel of `request`: RFB 3.8 with VNC authentication, a screen of `WIDTH` x
    `HEIGHT` blue pixels whose first pixel turns red once a key was pressed, and the events it received."""

    def __init__(self, request: str, *, paired: bool = True) -> None:
        self.tunnel = Tunnel(KEY, request, DEVICE)
        self.out: queue.Queue[bytes | str] = queue.Queue()
        self.buffer = b""
        self.step = 0
        self.challenge = os.urandom(16)
        self.events: list[tuple[Any, ...]] = []
        self.formats: list[bytes] = []
        self.encodings: list[tuple[int, ...]] = []
        self.pixels = bytearray(BLUE * (WIDTH * HEIGHT))
        if paired:
            self.out.put(vnc.PAIRED)
            self.say(vnc.RFB_VERSION)

    def say(self, data: bytes) -> None:
        self.out.put(self.tunnel.seal(data))

    def take(self, record: bytes) -> None:
        self.buffer += self.tunnel.open(record)
        while self.advance():
            pass

    def cut(self, size: int) -> bytes | None:
        if len(self.buffer) < size:
            return None
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def greet(self) -> bool:
        """One step of the handshake up to ServerInit; False while its message is incomplete."""
        data = self.cut((12, 1, 16, 1)[self.step])
        if data is None:
            return False
        right = data == vnc_response(PASSWORD, self.challenge)
        answers = (
            bytes([1, vnc.VNC_AUTH]),
            self.challenge,
            struct.pack(">I", 0 if right else 1),
            struct.pack(">HH16xI", WIDTH, HEIGHT, 4) + b"test",
        )
        self.say(answers[self.step])
        self.step += 1
        return True

    def advance(self) -> bool:
        """Read one whole message of the client and answer it; False while one is incomplete."""
        if self.step < 4:
            return self.greet()
        if not self.buffer:
            return False
        kind = self.buffer[0]
        if kind == 2 and len(self.buffer) >= 4:
            size = 4 + 4 * struct.unpack(">H", self.buffer[2:4])[0]
        else:
            size = {0: 20, 2: 4, 3: 10, 4: 8, 5: 6}[kind]
        data = self.cut(size)
        if data is None:
            return False
        if kind == 0:
            self.formats.append(data[4:])
        elif kind == 2:
            self.encodings.append(struct.unpack(f">{(size - 4) // 4}i", data[4:]))
        elif kind == 4:
            down, code = struct.unpack(">BxxI", data[1:])
            self.events.append(("key", down, code))
            self.pixels[0:4] = RED
        elif kind == 5:
            self.events.append(("pointer", *struct.unpack(">BHH", data[1:])))
        else:
            incremental, x, y, width, height = struct.unpack(">BHHHH", data[1:])
            self.events.append(("picture", incremental, x, y, width, height))
            self.say(struct.pack(">BxHHHHHi", 0, 1, 0, 0, WIDTH, HEIGHT, 0) + bytes(self.pixels))
        return True


class Relay:
    """`orch.sock` with the runner and the hub behind it, for the stream ops only (module docstring). `opening`
    replaces the answer of `stream.open`; `end` ends the stream for the tool once its messages are read."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.calls: list[dict[str, Any]] = []
        self.opening: dict[str, Any] | None = None
        self.paired = True
        self.end: str | None = None
        self.closed = threading.Event()
        self.server_of: dict[str, Server] = {}
        fake = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                for line in self.rfile:
                    message = json.loads(line)
                    try:
                        answer = {"id": message["id"], "ok": True, "result": fake.answer(message)}
                    except LookupError as refused:
                        answer = {"id": message["id"], "ok": False, "error": str(refused.args[0])}
                    try:
                        self.wfile.write((json.dumps(answer) + "\n").encode())
                        self.wfile.flush()
                    except OSError:  # the tool left a receive it no longer waits for
                        return

        self.server = socketserver.ThreadingUnixStreamServer(path, Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def answer(self, message: dict[str, Any]) -> dict[str, Any]:
        op, args = message["op"], message["args"]
        if op == "stream.open":
            self.calls.append(message)
            if self.opening is not None:
                if "error" in self.opening:
                    raise LookupError(self.opening["error"])
                return self.opening
            stream = f"stream-{len(self.server_of) + 1}"
            self.server_of[stream] = Server(args["target"].rsplit("/", 1)[1], paired=self.paired)
            return {"status": 101, "stream": stream}
        server = self.server_of.get(args["stream"])
        if server is None or self.closed.is_set():
            raise LookupError("not_found")
        if op == "stream.send":
            for sent in args["messages"]:
                server.take(b64u_decode(sent["b"]))
            if args.get("end") == "closed":
                self.closed.set()
            return {}
        assert op == "stream.recv"
        assert 0 <= args["wait"] <= 25
        try:
            first = server.out.get(timeout=0.02)
        except queue.Empty:
            return {"messages": [], "end": self.end}
        return {"messages": [{"t": first} if isinstance(first, str) else {"b": b64u_encode(first)}], "end": None}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def orch_relay() -> Iterator[Relay]:
    directory = tempfile.mkdtemp(prefix="tvnc", dir="/tmp")
    fake = Relay(os.path.join(directory, "orch.sock"))
    try:
        with relay.session_mode({relay.RELAY_ENV: fake.path}):
            yield fake
    finally:
        fake.close()
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vncview, "EVENT_SECONDS", 0.01)
    monkeypatch.setattr(vncview, "SETTLE_SECONDS", 0.1)


def decoded(data: bytes) -> tuple[int, int, bytes]:
    """`(width, height, rgb)` of a PNG file as `vncview.png` writes it."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    chunks: dict[bytes, bytes] = {}
    at = 8
    while at < len(data):
        (size,) = struct.unpack(">I", data[at : at + 4])
        kind, body = data[at + 4 : at + 8], data[at + 8 : at + 8 + size]
        assert struct.unpack(">I", data[at + 8 + size : at + 12 + size])[0] == zlib.crc32(kind + body)
        chunks[kind] = body
        at += 12 + size
    width, height, depth, colour = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    assert (depth, colour) == (8, 2)
    rows = zlib.decompress(chunks[b"IDAT"])
    stride = 1 + width * 3
    assert all(rows[row * stride] == 0 for row in range(height))
    return width, height, b"".join(rows[row * stride + 1 : (row + 1) * stride] for row in range(height))


def look(view: View, request: str | None = None) -> tuple[dict[str, Any], bytes | None]:
    request = request or uuid7()
    url = f"wss://hub.example/v1/vnc/{request}"
    return asyncio.run(
        vnc.viewed(url, HEADERS, KEY, request, PASSWORD, view=view, connect=vnc.tunnel_connect(), pair_seconds=5)
    )


# --- the agent opens and uses a screen through the relay ---------------------------------------------------------


def test_the_tool_looks_at_the_screen_and_acts_on_it_through_the_relay(orch_relay: Relay) -> None:
    request = uuid7()
    events = (
        Event("click", "1,2"),
        Event("type", "a"),
        Event("key", "ctrl+Return"),
        Event("scroll", "3,0,down"),
        Event("move", "0,0"),
        Event("pause", "0.01"),
    )
    found, picture = look(View(events, "screen.png"), request)
    assert found == {"width": WIDTH, "height": HEIGHT, "events": 6}
    # the upgrade is the tool's own signed request, for exactly the tunnel of its request
    assert [call["args"] for call in orch_relay.calls] == [{"target": f"/v1/vnc/{request}", "headers": HEADERS}]
    server = orch_relay.server_of["stream-1"]
    assert server.formats == [vncview.PIXEL_FORMAT]
    assert server.encodings == [(vncview.RAW,)]
    assert server.events == [
        ("pointer", 0, 1, 2),
        ("pointer", 1, 1, 2),
        ("pointer", 0, 1, 2),
        ("key", 1, ord("a")),
        ("key", 0, ord("a")),
        ("key", 1, 0xFFE3),
        ("key", 1, 0xFF0D),
        ("key", 0, 0xFF0D),
        ("key", 0, 0xFFE3),
        ("pointer", 0, 3, 0),
        ("pointer", 16, 3, 0),
        ("pointer", 0, 3, 0),
        ("pointer", 0, 0, 0),
        ("picture", 0, 0, 0, WIDTH, HEIGHT),  # one whole picture, after the events
    ]
    assert picture is not None
    width, height, rgb = decoded(picture)
    assert (width, height) == (WIDTH, HEIGHT)
    assert rgb[:3] == bytes([255, 0, 0])  # the key's effect is in the picture
    assert rgb[3:] == bytes([0, 0, 255]) * (WIDTH * HEIGHT - 1)
    assert orch_relay.closed.wait(5)  # the tool told the guest that it closed the stream


def test_a_look_without_events_changes_nothing_on_the_screen(orch_relay: Relay) -> None:
    found, picture = look(View((), "screen.png"))
    assert found["events"] == 0
    assert picture is not None
    assert decoded(picture)[2] == bytes([0, 0, 255]) * (WIDTH * HEIGHT)
    assert orch_relay.server_of["stream-1"].events == [("picture", 0, 0, 0, WIDTH, HEIGHT)]


def test_events_without_a_file_write_no_picture(orch_relay: Relay) -> None:
    found, picture = look(View((Event("key", "Tab"),), None))
    assert (found, picture) == ({"width": WIDTH, "height": HEIGHT, "events": 1}, None)
    assert orch_relay.server_of["stream-1"].events == [("key", 1, 0xFF09), ("key", 0, 0xFF09)]


def _agent(paths: list[tuple[str, bool]]) -> Any:
    def upgrade(path: str, *, relayed: bool = False) -> tuple[str, dict[str, str]]:
        paths.append((path, relayed))
        return "wss://hub.example" + path, dict(HEADERS)

    return SimpleNamespace(identity=None, upgrade=upgrade)


def _device(monkeypatch: pytest.MonkeyPatch, *steps: dict[str, Any]) -> list[tuple[str, Any]]:
    """The device answers the next `vnc.open` with `steps`; the requests that were sent."""
    sent: list[tuple[str, Any]] = []
    left = list(steps)

    def submit(account: Any, target: Any, kind: str, body: Any, **named: Any) -> dict[str, Any]:
        sent.append((kind, body))
        return {"id": uuid7(), "device": target[0], "keys": target[1]}

    monkeypatch.setattr(vnc, "submit", submit)
    monkeypatch.setattr(vnc, "wait", lambda account, prepared, seconds, steps: left.pop(0))
    monkeypatch.setattr(vnc, "device_keys", lambda account, device: "keys")
    monkeypatch.setattr(vnc, "session_row", lambda account, found: {"session": {"device_id": "device"}})
    monkeypatch.setattr(vnc, "resume", lambda account, found, kinds: {"id": found, "device": "device", "keys": "keys"})
    return sent


def _parsed(*argv: str) -> Any:
    return cli.build_parser().parse_args(["vnc", *argv])


@pytest.mark.parametrize("option", ["--login", "--session", "--mac"])
def test_the_command_of_a_session_opens_the_screen_and_writes_its_picture(
    option: str, orch_relay: Relay, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, output, paths = uuid7(), tmp_path / "screen.png", list[tuple[str, bool]]()
    sent = _device(monkeypatch, OFFER, {"step": "done", "reason": "ended"})
    args = _parsed(option, target, "--type", "ok", "--key", "Return", "--output", str(output))
    taken = vnc.command(_agent(paths), args, cast(Any, None))
    kind = option.lstrip("-")
    assert sent == [("vnc.open", {"kind": kind, "id": target})]
    assert (taken["step"], taken["reason"], taken["kind"], taken["id"], taken["local"]) == (
        "done",
        "ended",
        kind,
        target,
        "viewed",
    )
    size = output.stat().st_size
    assert taken["screen"] == {"width": WIDTH, "height": HEIGHT, "events": 2, "output": str(output), "bytes": size}
    assert decoded(output.read_bytes())[2][:3] == bytes([255, 0, 0])
    assert paths == [(f"/v1/vnc/{taken['request_id']}", True)]  # the upgrade is asked for as a relayed one
    assert PASSWORD not in repr(taken)
    assert b64u_encode(KEY) not in repr(taken)
    keys = [event for event in orch_relay.server_of["stream-1"].events if event[0] == "key"]
    assert [code for _kind, down, code in keys if down] == [ord("o"), ord("k"), 0xFF0D]


def test_the_command_joins_the_screen_the_person_opened_without_a_viewer(
    orch_relay: Relay, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, output = uuid7(), tmp_path / "screen.png"
    sent = _device(monkeypatch, OFFER)
    joined = vnc.command(_agent([]), _parsed("--join", root, "--output", str(output)), cast(Any, None))
    assert sent == [("vnc.open", {"join": True})]
    assert (joined["request_id"], joined["step"], joined["local"]) == (root, "joined", "viewed")
    assert decoded(output.read_bytes())[:2] == (WIDTH, HEIGHT)
    assert [call["args"]["target"] for call in orch_relay.calls] == [f"/v1/vnc/{root}"]


def test_the_events_keep_the_order_of_the_command_line_also_abbreviated() -> None:
    args = _parsed("--login", "r", "--key", "Tab", "--click=1,2,right", "--typ", "x", "--pause", "1", "--key", "a")
    assert args.events == [
        Event("key", "Tab"),
        Event("click", "1,2,right"),
        Event("type", "x"),
        Event("pause", "1"),
        Event("key", "a"),
    ]
    assert vnc.view_of(args) == View(tuple(args.events), None)
    assert vnc.view_of(_parsed("--login", "r")) is None
    assert vnc.view_of(_parsed("--login", "r", "--output", "x.png")) == View((), "x.png")


# --- what a session may and may not name -------------------------------------------------------------------------


def test_a_session_runs_vnc_with_a_view_and_never_with_a_path_of_its_own() -> None:
    stage = "/tmp/agent-stage-x"
    assert relay.refused_in_session(["vnc", "--login", "r", "--key", "Return"]) is False
    assert relay.refused_in_session(["vnc", "--join", "r", "--click", "1,2"]) is False
    assert relay.refused_in_session(["vnc", "--pass", "r"]) is False
    # the picture is a staged file of the call, never a path the agent names
    assert relay.refused_in_session(["vnc", "--login", "r", "--output", f"{stage}/out/screen.png"], stage) is False
    assert relay.refused_in_session(["vnc", "--login", "r", "--output", "/var/lib/agent-orch/state/keys"], stage)
    assert relay.refused_in_session(["vnc", "--login", "r", "--output", "/tmp/x.png"])
    # the trace of a person's viewer writes a path of this computer, also abbreviated
    assert relay.refused_in_session(["vnc", "--login", "r", "--trace", "/tmp/x"])
    assert relay.refused_in_session(["vnc", "--login", "r", "--tr=/tmp/x", "--key", "a"])
    assert relay.refused_in_session(["vnc", "--login", "r", "--trace", f"{stage}/out/t"], stage)


def test_in_a_session_the_command_needs_a_view(orch_relay: Relay, monkeypatch: pytest.MonkeyPatch) -> None:
    """A session has no viewer of a person to start: without a picture or an event the command is `invalid_argument`
    before any screen is asked for."""
    sent = _device(monkeypatch)
    for argv in (["--login", uuid7()], ["--join", uuid7()], ["--session", uuid7()]):
        with pytest.raises(PlatformError) as wrong:
            vnc.command(_agent([]), _parsed(*argv), cast(Any, None))
        assert (wrong.value.code, wrong.value.fields.get("reason")) == ("invalid_argument", "vnc_view")
    assert sent == []
    assert orch_relay.calls == []


def test_a_view_takes_neither_a_trace_nor_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _device(monkeypatch)
    traced = _parsed("--login", uuid7(), "--key", "a", "--trace", str(tmp_path / "trace"))
    with pytest.raises(PlatformError) as wrong:
        vnc.command(_agent([]), traced, cast(Any, None))
    assert (wrong.value.code, wrong.value.fields.get("reason")) == ("invalid_argument", "vnc_view")
    with pytest.raises(PlatformError) as wrong:
        vnc.command(_agent([]), _parsed("--pass", uuid7(), "--output", "x.png"), cast(Any, None))
    assert (wrong.value.code, wrong.value.fields.get("reason")) == ("invalid_argument", "vnc_target")
    assert sent == []
    assert not (tmp_path / "trace").exists()


@pytest.mark.parametrize(
    "event",
    [
        Event("key", "nokey"),
        Event("key", ""),
        Event("key", "ctrl+"),
        Event("type", "\x1b"),
        Event("type", "x" * (vncview.MAX_TEXT + 1)),
        Event("click", "1"),
        Event("click", "1,2,wheel"),
        Event("click", "-1,2"),
        Event("click", "1,2,left,left"),
        Event("move", "1,2,left"),
        Event("move", "123456,2"),
        Event("scroll", "1,2"),
        Event("scroll", "1,2,left"),
        Event("pause", "31"),
        Event("pause", "-1"),
        Event("pause", "nan"),
        Event("pause", "soon"),
        Event("drag", "1,2"),
    ],
    ids=repr,
)
def test_an_event_that_names_nothing_is_refused_before_a_screen_is_asked_for(event: Event) -> None:
    with pytest.raises(PlatformError) as wrong:
        vncview.checked([event])
    assert (wrong.value.code, wrong.value.fields.get("reason")) == ("invalid_argument", "vnc_view")


def test_the_events_of_one_command_are_bounded() -> None:
    most = [Event("key", "a")] * vncview.MAX_EVENTS
    assert len(vncview.checked(most)) == vncview.MAX_EVENTS
    with pytest.raises(PlatformError):
        vncview.checked([*most, Event("key", "a")])


def test_a_point_outside_the_screen_is_an_invalid_argument(orch_relay: Relay) -> None:
    with pytest.raises(PlatformError) as wrong:
        look(View((Event("click", f"{WIDTH},0"),), None))
    assert (wrong.value.code, wrong.value.fields.get("reason")) == ("invalid_argument", "vnc_view")
    assert orch_relay.server_of["stream-1"].events == []
    assert orch_relay.closed.wait(5)


def test_the_keys_with_a_name_and_every_character() -> None:
    assert vncview.key_codes("Return") == [0xFF0D]
    assert vncview.key_codes("F5") == [0xFFC2]
    assert vncview.key_codes("ctrl+shift+a") == [0xFFE3, 0xFFE1, ord("a")]
    assert vncview.key_codes("+") == [ord("+")]
    assert vncview.keysym("ä") == 0xE4
    assert vncview.keysym("€") == 0x01000000 + 0x20AC
    assert vncview.keysym("\n") == 0xFF0D


# --- an open that fails: refused, unreachable, ended -------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403, 404, 409])
def test_a_tunnel_the_hub_refuses_is_a_refusal_with_its_status(status: int, orch_relay: Relay) -> None:
    orch_relay.opening = {"status": status}
    with pytest.raises(PlatformError) as refused:
        look(View((), "screen.png"))
    error = refused.value
    assert (error.code, error.fields.get("reason"), error.fields.get("status")) == ("hub_refused", "vnc_tunnel", status)


@pytest.mark.parametrize("code", ["forbidden", "refused", "invalid_argument", "too_many"])
def test_a_stream_the_guest_or_the_runner_refuses_is_a_refusal(code: str, orch_relay: Relay) -> None:
    orch_relay.opening = {"error": code}
    with pytest.raises(PlatformError) as refused:
        look(View((), "screen.png"))
    assert (refused.value.code, refused.value.fields.get("status")) == ("hub_refused", 0)


@pytest.mark.parametrize("code", ["hub_unreachable", "timeout", "unavailable"])
def test_a_hub_that_was_not_reached_is_reported_as_that_never_as_a_refusal(code: str, orch_relay: Relay) -> None:
    orch_relay.opening = {"error": code}
    with pytest.raises(PlatformError) as unreachable:
        look(View((), "screen.png"))
    assert (unreachable.value.code, unreachable.value.fields.get("reason")) == ("hub_unreachable", "vnc_tunnel")


def test_a_relay_socket_that_is_gone_is_unreachable(tmp_path: Path) -> None:
    gone = {relay.RELAY_ENV: str(tmp_path / "none.sock")}
    with relay.session_mode(gone), pytest.raises(PlatformError) as unreachable:
        look(View((), "screen.png"))
    assert unreachable.value.code == "hub_unreachable"


def test_a_stream_the_runner_lost_is_unreachable_and_one_the_device_left_is_its_failure(orch_relay: Relay) -> None:
    orch_relay.paired = False  # the hub's socket says nothing: the device never joined
    orch_relay.end = "unreachable"
    with pytest.raises(PlatformError) as unreachable:
        look(View((), "screen.png"))
    assert (unreachable.value.code, unreachable.value.fields.get("reason")) == ("hub_unreachable", "vnc_tunnel")
    orch_relay.end = "closed"
    with pytest.raises(PlatformError) as ended:
        look(View((), "screen.png"))
    assert (ended.value.code, ended.value.fields.get("failure")) == ("device_request_failed", "unpaired")


def test_a_failed_look_writes_no_file(orch_relay: Relay, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orch_relay.opening = {"status": 403}
    output = tmp_path / "screen.png"
    _device(monkeypatch, OFFER)
    with pytest.raises(PlatformError) as refused:
        vnc.command(_agent([]), _parsed("--login", uuid7(), "--output", str(output)), cast(Any, None))
    assert refused.value.code == "hub_refused"
    assert not output.exists()


# --- the socket of the relay --------------------------------------------------------------------------------------


def test_the_relays_socket_names_why_it_ended_and_is_closed_afterwards(orch_relay: Relay) -> None:
    async def main(end: str) -> tuple[Any, str | None]:
        orch_relay.end = end
        async with relaystream.connect("wss://hub.example/v1/vnc/" + uuid7(), HEADERS) as socket:
            first = await socket.recv()
            await socket.recv()  # the server's version
            with pytest.raises(SocketClosed):
                await socket.recv()
            with pytest.raises(SocketClosed):
                await socket.send(b"x")
            return first, socket.reason

    for end in ("closed", "unreachable", "abandoned", "overflow", "ended"):
        assert asyncio.run(main(end)) == (vnc.PAIRED, end)


def test_only_the_signed_headers_and_the_path_of_the_url_reach_the_relay(orch_relay: Relay) -> None:
    async def main() -> None:
        extra = {**HEADERS, "Cookie": "c", "Host": "other.example"}
        async with relaystream.connect("wss://hub.example/v1/vnc/r?x=1", extra):
            pass

    orch_relay.opening = {"status": 404}
    with pytest.raises(HandshakeFailed) as refused:
        asyncio.run(main())
    assert refused.value.status == 404
    assert [call["args"] for call in orch_relay.calls] == [{"target": "/v1/vnc/r?x=1", "headers": HEADERS}]


def test_outside_a_session_there_is_no_stream_through_a_relay() -> None:
    async def main() -> None:
        async with relaystream.connect("wss://hub.example/v1/vnc/r", HEADERS):
            pass

    assert relay.relay_path() is None
    with pytest.raises(ValueError, match="session mode"):
        asyncio.run(main())
    assert vnc.tunnel_connect() is websocket_connect


def test_the_upgrade_of_a_session_is_signed_only_for_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AgentClient.__new__(AgentClient)

    def sign(method: str, target: str, body: bytes) -> Any:
        return SimpleNamespace(headers={"Agent-Key": f"{method} {target}"})

    signer = SimpleNamespace(sign=sign)
    client._client = cast(Any, SimpleNamespace(signer=signer, origin=SimpleNamespace(ws_base_url="wss://hub.example")))
    monkeypatch.setattr("agent_platform.hub.relay.relay_path", lambda: "/run/relay.sock")
    with pytest.raises(PlatformError) as refused:
        client.upgrade("/v1/vnc/x")
    assert refused.value.code == "not_in_session"
    assert client.upgrade("/v1/vnc/x", relayed=True) == ("wss://hub.example/v1/vnc/x", {"Agent-Key": "GET /v1/vnc/x"})
