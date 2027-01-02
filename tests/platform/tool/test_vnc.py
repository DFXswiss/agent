"""`agent-platform vnc` and `subscriptions add|login --vnc` against the hub double (ADR-106): a person's paired agent
opens the screen for its user (section 3b), the tunnel is listened for on the loopback only, the viewer is started by
the tool with the password handed over outside every program argument (Screen Sharing on macOS, `vncviewer`), only
the local connection that answers the one-time password in the tool's RFB handshake is joined and the tool
authenticates to the device's server,
the tunnel is read (and the hub's pings answered) while the person types, the device's records are opened with the
key of the `vnc` step, `needs_human` opens the connection by itself and the login is followed again afterwards; the
responses of `vnc.open` and the new login step are checked like every response."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Mapping
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from agent_platform import devicereq, subscriptions, vnc
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient
from agent_platform.vnc import vnc_response
from agent_platform.vnctrace import Trace, create
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.vnc.tunnel import DEVICE, SocketClosed, Tunnel, TunnelBroken, new_key

from .conftest import Tool
from .fakes.programs import BOTH, Program, runs_both
from .fakes.relay import Picture, opened, relay, respond
from .fakes.subscriptions import state_of
from .hubfake import HubFake, User
from .seeding import assign_device

PASSWORD = "Ab3dEf7h"
KEY = new_key()
OFFER = {"step": "vnc", "key": b64u_encode(KEY), "password": PASSWORD, "idle_seconds": 120}
NEEDS_HUMAN = {"step": "needs_human", "vnc_available": True}
OK = struct.pack(">I", 0)
FAILED = struct.pack(">II", 1, len(vnc.REFUSED)) + vnc.REFUSED
UNREACHABLE = struct.pack(">II", 1, len(vnc.UNREACHABLE)) + vnc.UNREACHABLE
"""The RFB 3.8 security results: accepted, refused for a wrong password, and refused because the device's screen did
not accept the tool's handshake."""
VIEWS: list[asyncio.Future[None]] = []
"""The viewers started by the tests (kept, so none is collected while it runs)."""


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    state_of(hub).announce = True


def screen_device(tool: Tool, hub: HubFake, account: User) -> str:
    _org, _wg, device = assign_device(tool, hub, account)
    runs_both(hub, device)
    state_of(hub).screens.add(device)
    return device


class Device:
    """The device's end of the tunnel in the test: says `paired` and serves RFB 3.8 with VNC authentication for
    `password` (version, the security types `types`, a challenge, the security result); after the client's next
    message (ClientInit) it sends `after` and closes. Records what the client sent; then answers the `vnc.open` (and,
    when given, the login) with their final responses. `version` replaces the server's version, `ok_tail` follows the
    security result in its record, `close_at` ends the stream with an empty chunk once the client sent that many
    messages."""

    def __init__(
        self,
        hub: HubFake | None = None,
        *,
        login_done: str | None = None,
        paired: str = vnc.PAIRED,
        password: str = PASSWORD,
        version: bytes = vnc.RFB_VERSION,
        types: bytes = bytes([1, vnc.VNC_AUTH]),
        after: bytes = b"hello",
        ok_tail: bytes = b"",
        close_at: int | None = None,
    ) -> None:
        self.hub = hub
        self.login_done = login_done
        self.paired = paired
        self.password = password
        self.version = version
        self.types = types
        self.after = after
        self.ok_tail = ok_tail
        self.close_at = close_at
        self.received: list[bytes] = []
        self.authenticated = False
        self.urls: list[tuple[str, dict[str, str]]] = []

    def connect(self, url: str, headers: Mapping[str, str]) -> Any:
        device = self
        request = url.rsplit("/", 1)[1]
        tunnel = Tunnel(KEY, request, DEVICE)
        challenge = os.urandom(16)
        self.urls.append((url, dict(headers)))

        class Socket:
            def __init__(self) -> None:
                self.outgoing: asyncio.Queue[Any] = asyncio.Queue()
                self.put(device.paired, device.version)

            def put(self, paired: str | None, *chunks: bytes) -> None:
                if paired is not None:
                    self.outgoing.put_nowait(paired)
                for chunk in chunks:
                    self.outgoing.put_nowait(tunnel.seal(chunk))

            async def recv(self) -> Any:
                return await self.outgoing.get()

            async def send(self, record: bytes) -> None:
                chunk = tunnel.open(record)
                device.received.append(chunk)
                step = len(device.received)
                if step == device.close_at:
                    self.put(None, b"")
                elif step == 1:
                    self.put(None, device.types)
                elif step == 2:
                    self.put(None, challenge)
                elif step == 3:
                    device.authenticated = chunk == vnc_response(device.password, challenge)
                    self.put(None, OK + device.ok_tail if device.authenticated else FAILED)
                elif step == 4:
                    self.put(None, device.after, b"")

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Any]:
            yield Socket()
            if device.hub is not None:
                respond(device.hub, request, {"step": "done", "reason": "ended"}, final=True)
            if device.login_done is not None:
                respond(cast(HubFake, device.hub), device.login_done, {"step": "done"}, final=True)

        return opened()


async def rfb_viewer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, password: str) -> bytes:
    """The person's viewer (RFB 3.8): answers the version, chooses VNC authentication, answers the challenge with
    `password` and, once accepted, sends ClientInit; the security result and everything after it until the end."""
    try:
        writer.write(await reader.readexactly(12))
        await reader.readexactly((await reader.readexactly(1))[0])
        writer.write(bytes([vnc.VNC_AUTH]))
        writer.write(vnc_response(password, await reader.readexactly(16)))
        result = await reader.readexactly(4)
        if result == OK:
            writer.write(b"\x01")
        return result + await reader.read()
    except asyncio.IncompleteReadError as ended:
        return ended.partial  # closed before the security result
    except ConnectionError:
        return b""


def viewer(seen: list[bytes], password: str = PASSWORD) -> vnc.Opener:
    """The person's viewer started for the tool's port; it answers with the password the tool hands over, else with
    `password`."""

    def opener(port: int, password: str = password) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            try:
                seen.append(await rfb_viewer(reader, writer, password))
            finally:
                writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    return opener


@BOTH
def test_vnc_takes_the_login_screen_over_through_the_tunnel(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    program: Program,
) -> None:
    screen_device(tool, hub, account)
    relay(hub).script[program.request] = [[(NEEDS_HUMAN, False)]]
    code, login = tool.run("subscriptions", "add", *program.flag, "--name", "Ada", "--automatic", "--wait", "1")
    assert code == 0, login
    assert login["step"] == "needs_human"
    assert login["next"] == (
        f"a person answers the check for humans: `agent-platform subscriptions check --request {login['request_id']} "
        "--out frame.jpg` writes its picture once the step is `verify`; or open its screen for your user with "
        f"`agent-platform vnc --login {login['request_id']}`"
    )
    without = subscriptions.next_step(
        {"id": login["request_id"], "kind": program.request}, {"step": "needs_human", "vnc_available": False}
    )
    assert without == login["next"].split("; or open")[0]  # a login without a screen names none
    relay(hub).script["vnc.open"] = [[(OFFER, False)]]
    device = Device(hub)
    seen: list[bytes] = []
    monkeypatch.setattr(vnc, "websocket_connect", device.connect)
    monkeypatch.setattr(vnc, "open_viewer", viewer(seen, "unknown1"))  # only the tool's hand-over is right
    code, taken = tool.run("vnc", "--login", login["request_id"], "--wait", "5")
    assert code == 0, taken
    assert (taken["step"], taken["reason"], taken["kind"]) == ("done", "ended", "login")
    assert taken["id"] == login["request_id"]
    assert taken["local"] == "peer_closed"
    assert seen == [OK + b"hello"]
    assert device.authenticated  # the tool answered the device's challenge with the one-time password
    assert device.received[:2] == [vnc.RFB_VERSION, bytes([vnc.VNC_AUTH])]
    assert device.received[3:] == [b"\x01"]  # then the viewer's ClientInit, through the tunnel
    request_id = taken["request_id"]
    stored = relay(hub).requests[request_id]
    assert stored["slot"] == login["request_id"]
    url, headers = device.urls[0]
    assert url.endswith(f"/v1/vnc/{request_id}")
    assert url.startswith("ws://")
    assert headers["Agent-Key"].startswith("agent.")
    assert PASSWORD not in repr(taken)
    told = capsys.readouterr().err
    assert "the screen opens in the viewer (viewer-double, 127.0.0.1:" in told
    assert PASSWORD not in told  # nothing for the person to type


@BOTH
def test_vnc_join_bridges_the_screen_the_person_opened(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    program: Program,
) -> None:
    """ADR-5429: `vnc --join REQUEST` asks the device of an offered screen for its key with the follow-up `{join:
    true}` and bridges it like a screen the tool asked for itself: one command, nothing to type, and neither the key
    nor the password in the result or on the terminal."""
    screen_device(tool, hub, account)
    relay(hub).script[program.request] = [[(NEEDS_HUMAN, False)]]
    code, login = tool.run("subscriptions", "add", *program.flag, "--name", "Ada", "--automatic", "--wait", "1")
    assert code == 0, login
    # the screen is opened and offered; its answer went to the one who opened it
    relay(hub).script["vnc.open"] = [[], [(OFFER, False)]]
    code, root = tool.run("vnc", "--login", login["request_id"], "--wait", "1")
    assert (code, root["step"]) == (0, "waiting"), root
    device = Device()
    seen: list[bytes] = []
    monkeypatch.setattr(vnc, "websocket_connect", device.connect)
    monkeypatch.setattr(vnc, "open_viewer", viewer(seen, "unknown1"))  # only the tool's hand-over is right
    code, joined = tool.run("vnc", "--join", root["request_id"], "--wait", "5")
    assert code == 0, joined
    assert (joined["step"], joined["local"]) == ("joined", "peer_closed")
    assert (joined["request_id"], joined["device_id"]) == (root["request_id"], root["device_id"])
    assert seen == [OK + b"hello"]
    assert device.authenticated
    url, headers = device.urls[0]
    assert url.endswith(f"/v1/vnc/{root['request_id']}")  # the tunnel of the screen the person opened
    assert headers["Agent-Key"].startswith("agent.")
    follow_ups = [r for r, stored in relay(hub).requests.items() if stored["follows"] == root["request_id"]]
    assert [opened(hub, request) for request in follow_ups] == [{"join": True}]
    told = capsys.readouterr()
    for secret in (PASSWORD, str(OFFER["key"])):
        assert secret not in repr(joined)
        assert secret not in told.err
        assert secret not in told.out
    # exactly one option names the screen
    code, both = tool.run("vnc", "--join", root["request_id"], "--pass", root["request_id"])
    assert (code, both["error"], both["reason"]) == (1, "invalid_argument", "vnc_target")


def test_vnc_pass_returns_the_one_time_pass_the_agent_asked_for() -> None:
    """ADR-5429: `vnc --pass REQUEST` is one request, and the pass is the command's result and nothing else."""
    request = uuid7()
    calls: list[tuple[str, str, object]] = []

    class Asked:
        def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
            calls.append((method, path, body))
            return {"pass": "p" * 43, "expires_in": 60}

    found = vnc.screen_pass(cast(Any, Asked()), request)
    assert found == {"request_id": request, "pass": "p" * 43, "expires_in": 60}
    assert calls == [("POST", f"/v1/vnc/{request}/passes", {})]
    with pytest.raises(PlatformError):
        vnc.screen_pass(cast(Any, Asked()), "not-a-request")
    assert len(calls) == 1


@BOTH
def test_subscriptions_add_with_vnc_opens_the_screen_by_itself_and_follows_the_login(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, program: Program
) -> None:
    screen_device(tool, hub, account)
    # the check for humans as the runner answers it: the picture into the hub's relay (`relay_picture`), then the
    # stored response `verify {frame}` without it (ADR-100 amendment of 2026-12-12: the hub stores no pictures)
    image = {"width": 960, "height": 600, "data": "AAAA"}
    relay(hub).script[program.request] = [[(NEEDS_HUMAN, False), (Picture(frame=1, image=image), False)]]
    relay(hub).script["vnc.open"] = [[(OFFER, False)]]
    seen: list[bytes] = []
    devices: list[Device] = []

    def connect(url: str, headers: Mapping[str, str]) -> Any:
        login = next(r for r, s in relay(hub).requests.items() if s["kind"] == program.request)
        devices.append(Device(hub, login_done=login))
        return devices[-1].connect(url, headers)

    monkeypatch.setattr(vnc, "websocket_connect", connect)
    monkeypatch.setattr(vnc, "open_viewer", viewer(seen))
    argv = ("subscriptions", "add", *program.flag, "--name", "Ada", "--automatic", "--vnc", "--wait", "5")
    code, added = tool.run(*argv)
    assert code == 0, added
    assert added["step"] == "done"
    assert added["vnc"]["reason"] == "ended"
    assert seen == [OK + b"hello"]
    body = opened(hub, added["request_id"])
    assert isinstance(body, dict)
    assert body["vnc"] is True


def test_without_a_device_that_announced_vnc_there_is_none(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).parallel.add(device)
    code, refused = tool.run("subscriptions", "add", "--name", "Ada", "--automatic", "--vnc", "--wait", "1")
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated")


def test_a_screen_the_device_does_not_have_is_its_failure(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(NEEDS_HUMAN, False)]]
    _code, login = tool.run("subscriptions", "add", "--name", "Ada", "--automatic", "--wait", "1")
    relay(hub).script["vnc.open"] = [[({"step": "failed", "code": "no_screen"}, True)]]
    code, failed = tool.run("vnc", "--login", login["request_id"], "--wait", "5")
    assert (code, failed["error"], failed["failure"]) == (1, "device_request_failed", "no_screen")


def test_exactly_one_target_and_a_wait_in_range(tool: Tool, hub: HubFake, account: User) -> None:
    for argv in (("vnc",), ("vnc", "--login", uuid7(), "--task", uuid7())):
        code, wrong = tool.run(*argv)
        assert (code, wrong["error"], wrong["reason"]) == (1, "invalid_argument", "vnc_target")
    code, wrong = tool.run("vnc", "--login", uuid7(), "--wait", "0")
    assert (code, wrong["error"]) == (1, "invalid_argument")


def _args(**given: Any) -> SimpleNamespace:
    """The options of `agent-platform vnc`: the ones `given`, the others as the command line leaves them."""
    left = {"login": None, "session": None, "task": None, "mac": None, "wait": 5, "trace": None}
    return SimpleNamespace(**{**left, **given})


PAIRED_AGENT = SimpleNamespace(
    identity=None,
    upgrade=lambda path, relayed=False: ("ws://hub.test" + path, {"Agent-Key": "agent.test"}),
)
"""The tool of a person's paired agent: since ADR-082 it has an identity of its own and holds none of the user."""


def _answers(monkeypatch: pytest.MonkeyPatch, *steps: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The device answers the next `vnc.open` with `steps`; the requests that were sent."""
    sent: list[tuple[Any, ...]] = []
    left = list(steps)

    def submit(account: Any, target: Any, kind: str, body: Any, **named: Any) -> dict[str, Any]:
        sent.append((account, kind, body, named))
        return {"id": uuid7(), "device": target[0], "keys": target[1]}

    monkeypatch.setattr(vnc, "submit", submit)
    monkeypatch.setattr(vnc, "wait", lambda account, prepared, seconds, steps: left.pop(0))
    monkeypatch.setattr(vnc, "device_keys", lambda account, device: "keys")
    monkeypatch.setattr(vnc, "session_row", lambda account, found: {"session": {"device_id": "device"}})
    return sent


@pytest.mark.parametrize("option", ["login", "session", "task", "mac"])
def test_the_paired_agent_of_a_person_opens_the_screen_connected(option: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-106 section 3b: an agent with an identity of its own opens every kind of screen for its user in the native
    viewer, which gets the password from the tool; it was refused (`human_only`) or sent to a web page before."""
    target, seen, device = uuid7(), list[bytes](), Device()
    monkeypatch.setattr(vnc, "resume", lambda account, found, kinds: {"id": found, "device": "device"})
    monkeypatch.setattr(vnc, "_open_browser_session", lambda account, task: task)
    sent = _answers(monkeypatch, OFFER, {"step": "done", "reason": "ended"})
    monkeypatch.setattr(vnc, "open_viewer", viewer(seen, "unknown1"))
    monkeypatch.setattr(vnc, "websocket_connect", device.connect)
    taken = vnc.command(cast(Any, PAIRED_AGENT), _args(**{option: target}), cast(Any, None))
    kind = "session" if option == "task" else option
    assert (taken["step"], taken["reason"], taken["kind"], taken["id"]) == ("done", "ended", kind, target)
    assert seen == [OK + b"hello"]
    assert device.authenticated
    assert [(kind, body) for _account, kind, body, _named in sent] == [("vnc.open", {"kind": kind, "id": target})]
    assert PASSWORD not in repr(taken)


def test_with_a_trace_the_messages_of_the_connection_are_noted_in_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-106 section 4c: on request the command writes type, size and time of each message, also of what the screen
    said with its security result; the viewer gets every byte as without it."""
    init = struct.pack(">HH", 20, 10) + bytes([32]) + bytes(15) + struct.pack(">I", 0)
    empty_clipboard = struct.pack(">BxxxI", 3, 0)
    seen: list[bytes] = []
    device = Device(ok_tail=init[:5], after=init[5:] + empty_clipboard)
    _answers(monkeypatch, OFFER, {"step": "done", "reason": "ended"})
    monkeypatch.setattr(vnc, "open_viewer", viewer(seen))
    monkeypatch.setattr(vnc, "websocket_connect", device.connect)
    path = tmp_path / "trace"
    taken = vnc.command(cast(Any, PAIRED_AGENT), _args(session=uuid7(), trace=str(path)), cast(Any, None))
    assert (taken["reason"], taken["local"], taken["trace"]) == ("ended", "peer_closed", str(path))
    assert seen == [OK + init + empty_clipboard]
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [(line["from"], line["type"], line["size"]) for line in lines] == [
        ("viewer", "ClientInit", 1),
        ("screen", "ServerInit", 24),
        ("screen", "ServerCutText", 8),
        ("tool", "peer_closed", 0),
    ]
    _no_secret(path.read_text(encoding="utf-8"))


def test_a_trace_ends_named_when_the_tunnel_breaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def breaks(*ends: Any) -> str:
        raise TunnelBroken("record_invalid")

    monkeypatch.setattr(vnc, "splice", breaks)
    path = tmp_path / "trace"
    descriptor = create(str(path))
    try:
        with pytest.raises(TunnelBroken):
            _bridge(Device().connect, viewer([]), trace=Trace(descriptor))
    finally:
        os.close(descriptor)
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["type"] == "broken"


def _no_secret(result: object) -> None:
    assert PASSWORD not in repr(result)
    assert str(OFFER["key"]) not in repr(result)


def test_a_late_final_response_puts_neither_password_nor_key_into_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """The newest response is still the offer when the device's final one does not come in time: the result says
    `waiting` and why the connection ended here, and nothing of the offer."""
    _answers(monkeypatch, OFFER, OFFER)
    monkeypatch.setattr(vnc, "open_viewer", viewer([]))
    monkeypatch.setattr(vnc, "websocket_connect", Device().connect)
    session = uuid7()
    taken = vnc.command(cast(Any, PAIRED_AGENT), _args(session=session), cast(Any, None))
    assert set(taken) == {"request_id", "device_id", "step", "kind", "id", "local"}
    assert (taken["step"], taken["local"], taken["id"]) == ("waiting", "peer_closed", session)
    _no_secret(taken)


def test_a_late_final_response_puts_no_secret_into_the_result_of_a_login(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(NEEDS_HUMAN, False)]]

    def connect(url: str, headers: Mapping[str, str]) -> Any:
        login = next(r for r, s in relay(hub).requests.items() if s["kind"] == "claude.login")
        return Device(hub, login_done=login).connect(url, headers)

    relay(hub).script["vnc.open"] = [[(OFFER, False)]]
    monkeypatch.setattr(vnc, "wait", lambda account, prepared, seconds, steps: OFFER)
    monkeypatch.setattr(vnc, "websocket_connect", connect)
    monkeypatch.setattr(vnc, "open_viewer", viewer([]))
    code, added = tool.run("subscriptions", "add", "--name", "Ada", "--automatic", "--vnc", "--wait", "5")
    assert (code, added["step"], added["vnc"]["step"]) == (0, "done", "waiting")
    _no_secret(added)


def test_a_viewer_that_cannot_start_leaves_neither_listener_nor_pipe_open(monkeypatch: pytest.MonkeyPatch) -> None:
    ports: list[int] = []

    def opener(port: int) -> str:
        ports.append(port)
        raise OSError("no viewer")

    with pytest.raises(OSError, match="no viewer"):
        _bridge(Device().connect, opener)
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", ports[0]), timeout=5)

    pipes: list[tuple[int, int]] = []
    pipe = os.pipe

    def kept() -> tuple[int, int]:
        pipes.append(pipe())
        return pipes[-1]

    def full(descriptor: int, data: bytes) -> int:
        raise OSError("not written")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/vncviewer")
    monkeypatch.setattr(os, "pipe", kept)
    monkeypatch.setattr(os, "write", full)
    with pytest.raises(OSError, match="not written"):
        vnc.open_viewer(5900, PASSWORD, platform="linux")
    for descriptor in pipes[0]:
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(descriptor)


def test_a_runner_that_still_refuses_an_agent_is_outdated(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, {"step": "failed", "code": "forbidden"})
    with pytest.raises(PlatformError) as refused:
        vnc.command(cast(Any, PAIRED_AGENT), _args(session=uuid7()), cast(Any, None))
    assert (refused.value.code, refused.value.fields["reason"]) == ("no_device", "device_outdated")
    assert "device list" in str(refused.value.to_json()["next"])


def test_the_session_and_task_targets_name_the_sessions_device(monkeypatch: pytest.MonkeyPatch) -> None:
    session, device = uuid7(), uuid7()
    rows: dict[str, Any] = {session: {"session": {"device_id": device}}}
    monkeypatch.setattr(vnc, "session_row", lambda account, found: rows[found])
    listed = {"browsers": [{"session_id": uuid7(), "state": "closed"}, {"session_id": session, "state": "open"}]}
    monkeypatch.setattr("agent_platform.browser.browsers", lambda account, s, task: listed)
    args = SimpleNamespace(login=None, session=session, task=None)
    assert vnc.target_of(cast(Any, None), args) == ("session", session, device, None)
    args = SimpleNamespace(login=None, session=None, task=uuid7())
    assert vnc.target_of(cast(Any, None), args) == ("session", session, device, None)
    # the dedicated Mac a session works on (ADR-325 section 4)
    mac_args = SimpleNamespace(login=None, session=None, task=None, mac=session)
    assert vnc.target_of(cast(Any, None), mac_args) == ("mac", session, device, None)
    with pytest.raises(PlatformError):
        vnc.target_of(cast(Any, None), SimpleNamespace(login=None, session=session, task=None, mac=session))
    rows[session] = {"session": {"device_id": None}}
    with pytest.raises(PlatformError) as stopped:
        vnc.target_of(cast(Any, None), args)
    assert stopped.value.fields["reason"] == "session_not_running"
    listed["browsers"] = []
    with pytest.raises(PlatformError) as none:
        vnc.target_of(cast(Any, None), args)
    assert none.value.fields["failure"] == "no_screen"


def test_a_device_the_user_cannot_address_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vnc, "target_of", lambda account, args: ("session", uuid7(), uuid7(), None))
    monkeypatch.setattr(vnc, "device_keys", lambda account, device: None)
    account = SimpleNamespace(identity=object())
    with pytest.raises(PlatformError) as refused:
        vnc.command(cast(Any, account), _args(session=uuid7()), cast(Any, None))
    assert (refused.value.code, refused.value.fields["reason"]) == ("no_device", "device_not_assigned")


def test_the_viewer_of_the_webs_button_is_started_with_the_port_only(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []
    monkeypatch.setattr("subprocess.Popen", lambda argv: started.append(list(argv)))
    assert vnc.open_viewer(5901, platform="darwin") == "screen_sharing"
    assert started == [["open", "vnc://127.0.0.1:5901"]]
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/vncviewer")
    assert vnc.open_viewer(5901, platform="linux") == "vncviewer"
    assert started[-1] == ["/usr/bin/vncviewer", "127.0.0.1::5901"]
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert vnc.open_viewer(5901, platform="linux") is None


def test_screen_sharing_gets_the_password_on_the_scripts_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[list[str], str]] = []
    ends: list[int | Exception] = [0, 1, FileNotFoundError("osascript"), subprocess.TimeoutExpired("osascript", 30)]

    def run(argv: list[str], *, input: str, **named: Any) -> Any:
        ran.append((argv, input))
        end = ends.pop(0)
        if isinstance(end, Exception):
            raise end
        return SimpleNamespace(returncode=end)

    monkeypatch.setattr("subprocess.run", run)
    assert vnc.open_viewer(5901, PASSWORD, platform="darwin") == "screen_sharing"
    assert ran == [(["osascript", "-"], f'open location "vnc://:{PASSWORD}@127.0.0.1:5901"\n')]
    for _ in range(3):  # macOS refused the address, has no `osascript`, or did not answer
        assert vnc.open_viewer(5901, PASSWORD, platform="darwin") is None


def test_vncviewer_reads_the_password_file_from_a_pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real program started like the viewer: it reads the file its `-passwd` names; no argument holds the password."""
    program, out = tmp_path / "vncviewer", tmp_path / "out"
    program.write_text(f'#!/bin/sh\ncat "$2" > {out}.part\necho "$1 $3" > {out}.args\nmv {out}.part {out}\n')
    program.chmod(0o755)
    monkeypatch.setattr("shutil.which", lambda name: str(program))
    started: list[list[str]] = []
    popen = subprocess.Popen

    def start(argv: list[str], **named: Any) -> Any:
        started.append(argv)
        return popen(argv, **named)

    monkeypatch.setattr("subprocess.Popen", start)
    assert vnc.open_viewer(5901, "password", platform="linux") == "vncviewer"
    for _ in range(500):
        if out.exists():
            break
        time.sleep(0.01)
    assert out.read_bytes() == bytes.fromhex("dbd83cfd727a1458")  # as `vncpasswd -f` writes it for "password"
    assert Path(f"{out}.args").read_text() == "-passwd 127.0.0.1::5901\n"
    assert not any(argument == "password" for argument in started[0])


def test_the_password_is_told_only_where_no_viewer_started(capsys: pytest.CaptureFixture[str]) -> None:
    vnc._tell(5901, PASSWORD, "screen_sharing")
    assert PASSWORD not in capsys.readouterr().err
    vnc._tell(5901, PASSWORD, None)
    assert f"VNC on 127.0.0.1:5901, one-time password {PASSWORD}" in capsys.readouterr().err


def test_the_answer_to_a_challenge_is_des_under_the_bit_reversed_password() -> None:
    # the answer was computed independently with `openssl enc -des-ecb -nopad -K 8246cc26a266ec16`
    assert vnc_response(PASSWORD, bytes(range(16))) == bytes.fromhex("4bac91fed2322a73783d686a4e9d49f5")
    assert vnc_response("short", bytes(16)) == vnc_response("short\0\0\0", bytes(16))  # padded with zero bytes


def _bridge(connect: Any, opener: vnc.Opener, **options: Any) -> str:
    return _bridged(connect, opener, **options)[0]


def _bridged(connect: Any, opener: vnc.Opener, **options: Any) -> tuple[str, vnc.Failed | None]:
    request = uuid7()
    url = "ws://hub.test/v1/vnc/" + request

    async def main() -> tuple[str, vnc.Failed | None]:
        VIEWS.clear()
        result = await vnc.bridge(url, {}, KEY, request, PASSWORD, opener=opener, connect=connect, **options)
        await asyncio.gather(*VIEWS)  # the viewers saw the end too
        return result

    return asyncio.run(main())


async def _until_closed(reader: asyncio.StreamReader) -> bytes:
    try:
        return await reader.read()
    except ConnectionError:
        return b"reset"


def test_only_the_viewer_that_answers_the_one_time_password_is_joined() -> None:
    device = Device()
    got: dict[str, bytes] = {}

    def opener(port: int) -> str:
        async def silent() -> None:  # connects first and never answers
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            got["silent"] = await _until_closed(reader)
            writer.close()

        async def wrong() -> None:  # answers with another password
            await asyncio.sleep(0.05)
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            got["wrong"] = await rfb_viewer(reader, writer, "Wr0ngPw1")
            writer.close()

        async def person() -> None:
            await asyncio.sleep(0.3)
            got["tunnels_before_the_person"] = bytes([len(device.urls)])  # the device is paired while the person types
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            got["person"] = await rfb_viewer(reader, writer, PASSWORD)
            writer.close()
            with pytest.raises(OSError, match="Connect call failed"):
                await asyncio.open_connection(vnc.HOST, port)  # no further local connection

        VIEWS.extend(asyncio.ensure_future(view()) for view in (silent, wrong, person))
        return "viewer-double"

    assert _bridge(device.connect, opener) == "peer_closed"
    assert got["silent"] == vnc.RFB_VERSION  # only the tool's own handshake, closed once the person was joined
    assert got["wrong"] == FAILED  # refused by the tool, nothing reached the device
    assert got["person"] == OK + b"hello"
    assert got["tunnels_before_the_person"] == b"\x01"
    assert len(device.urls) == 1
    assert device.authenticated


def test_of_two_viewers_with_the_password_at_once_one_is_joined() -> None:
    seen: list[bytes] = []

    def two(port: int) -> str:
        async def one() -> bytes:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            try:
                return await rfb_viewer(reader, writer, PASSWORD)
            finally:
                writer.close()

        async def view() -> None:
            seen.extend(sorted(await asyncio.gather(one(), one())))

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    assert _bridge(Device().connect, two) == "peer_closed"
    assert seen == [b"", OK + b"hello"]  # the other one was closed without a security result


def _reason(text: bytes) -> bytes:
    return struct.pack(">I", len(text)) + text


async def _handshake(port: int, version: bytes, password: str = PASSWORD, chosen: int = vnc.VNC_AUTH) -> bytes:
    """A viewer of `version` with the handshake of that version (RFC 6143 section 7.1 and appendix A), 3.8 for every
    higher one; the security result and everything after it, or what came instead of the handshake's next step."""
    reader, writer = await asyncio.open_connection(vnc.HOST, port)
    try:
        assert await reader.readexactly(12) == vnc.RFB_VERSION
        writer.write(version)
        if version == b"RFB 003.003\n":
            assert await reader.readexactly(4) == struct.pack(">I", vnc.VNC_AUTH)  # told, not chosen
        else:
            offered = await reader.readexactly(1)
            if offered == b"\0":
                return offered + await reader.read()
            assert offered + await reader.readexactly(1) == bytes([1, vnc.VNC_AUTH])
            writer.write(bytes([chosen]))
            if chosen != vnc.VNC_AUTH:
                return await reader.read()
        writer.write(vnc_response(password, await reader.readexactly(vnc.CHALLENGE_BYTES)))
        result = await reader.readexactly(4)
        if result == OK:
            writer.write(b"\x01")
        return result + await reader.read()
    finally:
        writer.close()


def _speaks(got: list[bytes], *handshake: Any) -> vnc.Opener:
    def opener(port: int) -> str:
        async def view() -> None:
            got.append(await _handshake(port, *handshake))

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    return opener


def _both_ends(connect: Any, opener: vnc.Opener, button: bool, **options: Any) -> tuple[str, vnc.Failed | None]:
    """`bridge`, or with `button` `hand_over`, with a short time for another try."""
    return (_handed_over if button else _bridged)(connect, opener, **{"retry_seconds": 0.05, **options})


WAYS = pytest.mark.parametrize("button", [False, True], ids=["bridge", "hand_over"])


@WAYS
@pytest.mark.parametrize("version", [b"RFB 003.889\n", b"RFB 003.008\n", b"RFB 003.007\n", b"RFB 003.003\n"])
def test_a_viewer_is_joined_with_the_handshake_of_its_own_version(version: bytes, button: bool) -> None:
    """macOS Screen Sharing says 3.889, which the tool closed without a word."""
    device, got = Device(), list[bytes]()
    assert _both_ends(device.connect, _speaks(got, version), button) == ("peer_closed", None)
    assert got == [OK + b"hello"]
    assert device.authenticated
    assert device.received[0] == vnc.RFB_VERSION  # the device's server always gets the tool's own version
    assert device.received[3:] == [b"\x01"]


@WAYS
@pytest.mark.parametrize(
    ("version", "told"),
    [
        (b"RFB 003.889\n", FAILED),
        (b"RFB 003.008\n", FAILED),
        (b"RFB 003.007\n", FAILED[:4]),  # no reason before 3.8
        (b"RFB 003.003\n", FAILED[:4]),
    ],
)
def test_a_wrong_password_is_refused_in_every_version(
    version: bytes, told: bytes, button: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    device, got = Device(), list[bytes]()
    local, failure = _both_ends(device.connect, _speaks(got, version, "Wr0ngPw1"), button)
    assert local == ("password" if button else "handshake_failed")
    assert failure is not None
    assert failure.result() == {"step": "password", "reason": "refused"}  # nothing of the answer
    assert got == [told]
    assert not device.authenticated
    assert "its handshake failed (step password, refused)\n" in capsys.readouterr().err


@WAYS
@pytest.mark.parametrize(
    ("handshake", "told", "result"),
    [
        (
            (b"RFB 004.001\n",),
            b"\0" + _reason(vnc.VERSION_REFUSED),
            {"step": "version", "reason": "refused", "received": "RFB 004.001"},
        ),
        (
            (b"GET / HTTP/1",),
            b"\0" + _reason(vnc.VERSION_REFUSED),
            {"step": "version", "reason": "refused", "received": "GET / HTTP/1"},
        ),
        (
            (b"RFB 3.8\n",),  # too short: refused at once, not waited for
            b"\0" + _reason(vnc.VERSION_REFUSED),
            {"step": "version", "reason": "refused", "received": "RFB 3.8"},
        ),
        (
            (b"RFB 003.889\n", PASSWORD, 30),
            struct.pack(">I", 1) + _reason(vnc.TYPE_REFUSED),
            {"step": "security_type", "reason": "refused", "received": "30"},
        ),
        (
            (b"RFB 003.007\n", PASSWORD, 1),
            struct.pack(">I", 1),
            {"step": "security_type", "reason": "refused", "received": "1"},
        ),
    ],
)
def test_a_handshake_the_tool_refuses_is_said_to_the_viewer_on_stderr_and_in_the_result(
    handshake: tuple[Any, ...], told: bytes, result: dict[str, str], button: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    device, got = Device(), list[bytes]()
    begun = time.monotonic()
    local, failure = _both_ends(device.connect, _speaks(got, *handshake), button, accept_seconds=60)
    assert time.monotonic() - begun < 30  # not the whole time a viewer may take
    assert local == "handshake_failed"
    assert failure is not None
    assert failure.result() == result
    assert got == [told]
    assert not device.authenticated
    err = capsys.readouterr().err
    assert f"(step {result['step']}, refused, received {result['received']})\n" in err
    assert PASSWORD not in err


@WAYS
def test_connections_that_only_look_use_neither_the_listener_nor_its_time_up(
    button: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """A viewer may probe first: connections closed before the version, after it and after the types, longer ago than
    the time for another try, then the real one."""
    device, got = Device(), list[bytes]()

    def opener(port: int) -> str:
        async def view() -> None:
            for said, then in ((b"", 0), (b"RFB 003.889\n", 2), (b"RFB 003.889\n\x02", 2 + vnc.CHALLENGE_BYTES)):
                reader, writer = await asyncio.open_connection(vnc.HOST, port)
                await reader.readexactly(12)
                writer.write(said)
                await reader.readexactly(then)
                writer.close()
                await asyncio.sleep(0.2)
            got.append(await _handshake(port, b"RFB 003.889\n"))

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    assert _both_ends(device.connect, opener, button) == ("peer_closed", None)
    assert got == [OK + b"hello"]
    err = capsys.readouterr().err
    for step in ("version", "security_type", "password"):
        assert f"(step {step}, closed)\n" in err


@WAYS
def test_a_viewer_that_connects_again_after_a_refusal_is_joined(button: bool) -> None:
    device, got = Device(), list[bytes]()

    def opener(port: int) -> str:
        async def view() -> None:
            got.append(await _handshake(port, b"RFB 004.001\n"))
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            try:
                await reader.readexactly(12)
                await asyncio.sleep(0.3)  # an open handshake is waited for, longer than the time for another try
                got.append(await rfb_rest(reader, writer))
            finally:
                writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    async def rfb_rest(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes:
        writer.write(b"RFB 003.889\n")
        await reader.readexactly(2)
        writer.write(bytes([vnc.VNC_AUTH]))
        writer.write(vnc_response(PASSWORD, await reader.readexactly(vnc.CHALLENGE_BYTES)))
        result = await reader.readexactly(4)
        writer.write(b"\x01")
        return result + await reader.read()

    assert _both_ends(device.connect, opener, button) == ("peer_closed", None)
    assert got[1] == OK + b"hello"


@WAYS
@pytest.mark.parametrize("sent", [b"", b"RFB 003"])
def test_a_connection_that_never_says_its_version_is_named(
    sent: bytes, button: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vnc, "VERSION_SECONDS", 0.05)
    local, failure = _both_ends(Device().connect, _stays(sent), button, accept_seconds=0.5)
    assert local == "handshake_failed"
    assert failure is not None
    received = {"received": sent.decode()} if sent else {}
    assert failure.result() == {"step": "version", "reason": "timeout", **received}


@WAYS
@pytest.mark.parametrize("sent", [b"", b"RFB 003"])
def test_a_connection_that_never_says_its_version_shortens_nothing(
    sent: bytes, button: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool refused nothing: the real viewer comes later than the time for another try and is joined."""
    monkeypatch.setattr(vnc, "VERSION_SECONDS", 0.2)
    device, got = Device(), list[bytes]()

    def opener(port: int) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(sent)
            await _until_closed(reader)
            writer.close()
            await asyncio.sleep(0.4)
            got.append(await _handshake(port, b"RFB 003.889\n"))

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    assert _both_ends(device.connect, opener, button) == ("peer_closed", None)
    assert got == [OK + b"hello"]


@pytest.mark.parametrize(
    ("button", "messages", "local"),
    [(False, 0, "unpaired"), (False, 2, "refused"), (True, 4, "refused")],
    ids=["bridge-before-the-device-joined", "bridge", "hand_over"],
)
def test_a_handshake_the_devices_end_cuts_off_is_named(
    button: bool, messages: int, local: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The device goes after its first `messages` while a viewer waits for its person's password: the result keeps the
    device's reason and names the open handshake."""
    at_the_password = asyncio.Event()

    @contextlib.asynccontextmanager
    async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        async with Device().connect(url, headers) as inner:

            class Socket:
                received = 0
                send = inner.send

                async def recv(self) -> Any:
                    self.received += 1
                    if self.received <= messages:
                        return await inner.recv()
                    await at_the_password.wait()
                    raise SocketClosed

            yield Socket()

    def opener(port: int) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(b"RFB 003.889\n\x02")
            await reader.readexactly(12 + 2 + vnc.CHALLENGE_BYTES)
            at_the_password.set()
            await _until_closed(reader)
            writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    ended, failure = _both_ends(connect, opener, button, accept_seconds=60)
    assert ended == local
    assert failure is not None
    assert failure.result() == {"step": "password", "reason": "ended"}
    assert capsys.readouterr().err.count("its handshake failed (step password, ended)\n") == 1


class Unwritable:
    """A stderr that takes nothing any more."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def write(self, text: str) -> int:
        raise self.error

    def flush(self) -> None:
        raise self.error


@pytest.mark.parametrize("error", [OSError, TimeoutError])  # a connection the system gives up is a TimeoutError
@pytest.mark.parametrize("gone", [None, BrokenPipeError("its reader is gone"), ValueError("it is closed")], ids=repr)
@pytest.mark.parametrize(
    ("button", "messages"),
    [(False, -1), (False, 0), (False, 2), (True, 4)],
    ids=["bridge-at-the-upgrade", "bridge-before-the-device-joined", "bridge", "hand_over"],
)
def test_a_handshake_open_while_the_connection_to_the_hub_fails_is_named(
    *,
    button: bool,
    messages: int,
    gone: Exception | None,
    error: type[OSError],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The viewer already waits for its person's password when the network fails, at the upgrade (-1) or after the
    device's first `messages`: the command keeps that error, also when stderr is `gone` by then."""
    at_the_password = asyncio.Event()

    async def fails() -> None:
        await at_the_password.wait()
        raise error("the network is down")

    @contextlib.asynccontextmanager
    async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        if messages < 0:
            await fails()
        async with Device().connect(url, headers) as inner:

            class Socket:
                received = 0
                send = inner.send

                async def recv(self) -> Any:
                    self.received += 1
                    if self.received > messages:
                        await fails()
                    return await inner.recv()

            yield Socket()

    def opener(port: int) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(b"RFB 003.889\n\x02")
            await reader.readexactly(12 + 2 + vnc.CHALLENGE_BYTES)
            if gone is not None:
                monkeypatch.setattr(sys, "stderr", Unwritable(gone))
            at_the_password.set()
            await _until_closed(reader)
            writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    with pytest.raises(error, match="the network is down"):
        _both_ends(connect, opener, button, accept_seconds=60)
    named = capsys.readouterr().err.count("its handshake failed (step password, ended)\n")
    assert named == (1 if gone is None else 0)


@pytest.mark.parametrize(
    ("button", "messages"),
    [(False, 0), (True, 0), (True, 2)],
    ids=["bridge", "hand_over-before-the-viewer", "hand_over-with-the-answer"],
)
def test_a_connection_given_up_while_the_tool_talks_to_the_device_is_that_error(button: bool, messages: int) -> None:
    """The system ends the connection to the hub as timed out when the tool sends after its first `messages`: no limit
    of the tool ran out, and the device refused nothing."""

    @contextlib.asynccontextmanager
    async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        async with Device().connect(url, headers) as inner:

            class Socket:
                sent = 0
                recv = inner.recv

                async def send(self, record: bytes) -> None:
                    self.sent += 1
                    if self.sent > messages:
                        raise TimeoutError("the connection timed out")
                    await inner.send(record)

            yield Socket()

    def opener(port: int) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(b"RFB 003.889\n\x02")
            await reader.readexactly(12 + 2)
            writer.write(vnc_response(PASSWORD, await reader.readexactly(vnc.CHALLENGE_BYTES)))
            await _until_closed(reader)
            writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    with pytest.raises(TimeoutError, match="the connection timed out"):
        _both_ends(connect, opener, button, accept_seconds=60)


@pytest.mark.parametrize("closed", ["pipe", "start"])
def test_a_lost_stderr_changes_neither_the_exit_code_nor_stdout(closed: str) -> None:
    """In a process of its own: its reader went away, or it was closed from the start."""
    code = "import sys; from agent_platform import vnc; sys.stdin.read(); vnc._say('a'); vnc._say('b'); print('result')"
    argv = [sys.executable, "-c", code]
    if closed == "start":
        argv = ["/bin/sh", "-c", 'exec "$0" "$@" 2>&-', *argv]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        process.stderr.close()
        process.stdin.close()
        assert process.stdout.read() == b"result\n"
        assert process.wait(60) == 0


def test_a_lost_stderr_hides_nothing_in_a_process_without_free_descriptors() -> None:
    """Nothing can be opened in the place of stderr: the error the command ends with stays that error."""
    code = (
        "import resource, sys; from agent_platform import vnc; sys.stdin.read()\n"
        "resource.setrlimit(resource.RLIMIT_NOFILE, (3, 3))\n"
        "try:\n    try:\n        raise ConnectionError('the network is down')\n    finally:\n        vnc._say('a')\n"
        "except OSError as error:\n    print(error)\n"
    )
    pipe = subprocess.PIPE
    with subprocess.Popen([sys.executable, "-c", code], stdin=pipe, stdout=pipe, stderr=pipe) as process:
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        process.stderr.close()
        process.stdin.close()
        assert process.stdout.read() == b"the network is down\n"
        assert process.wait(60) == 0


def test_without_a_stderr_nothing_goes_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stderr", None)
        vnc._tell(5901, PASSWORD, None)
    assert capsys.readouterr().out == ""


def test_the_listening_ends_even_when_an_open_handshake_cannot_be_named(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        at_the_handshake = asyncio.Event()

        async def answer(viewer: vnc.Viewer) -> None:
            at_the_handshake.set()
            await _until_closed(viewer.reader)
            raise vnc.Failed("version", "closed")

        def fails(failure: vnc.Failed) -> None:
            raise RuntimeError("not named")

        viewers = vnc.Viewers(answer)
        reader, writer = await asyncio.open_connection(vnc.HOST, await viewers.listen())
        await at_the_handshake.wait()
        monkeypatch.setattr(viewers, "note", fails)
        with pytest.raises(RuntimeError, match="not named"):
            await viewers.close()
        assert not viewers.server.is_serving()
        assert viewers.chosen.cancelled()
        assert await asyncio.wait_for(_until_closed(reader), 10) == b""
        writer.close()

    asyncio.run(main())


@pytest.mark.parametrize("joined", [False, True])
def test_a_connection_handled_after_the_listening_ended_gets_no_handshake(
    joined: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop accepted it before `stop`, but its handler runs afterwards: `stop` could not close it."""

    async def main() -> tuple[bytes, list[vnc.Viewer]]:
        answered: list[vnc.Viewer] = []
        accepted, ended = asyncio.Event(), asyncio.Event()

        async def answer(viewer: vnc.Viewer) -> None:
            answered.append(viewer)

        viewers = vnc.Viewers(answer)
        arrive = viewers._arrive

        async def late(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            accepted.set()
            await ended.wait()
            await arrive(reader, writer)

        monkeypatch.setattr(viewers, "_arrive", late)
        reader, writer = await asyncio.open_connection(vnc.HOST, await viewers.listen())
        await accepted.wait()
        if joined:
            viewers.chosen.set_result(cast(Any, None))
        viewers.stop()
        ended.set()
        said = await asyncio.wait_for(_until_closed(reader), 10)
        writer.close()
        assert not viewers.waiting
        return said, answered

    assert asyncio.run(main()) == (b"", [])


def test_an_open_handshake_beside_the_chosen_connection_is_no_failure() -> None:
    async def main() -> vnc.Failed | None:
        viewers = vnc.Viewers(lambda viewer: vnc.admit(viewer, PASSWORD))
        viewer = vnc.Viewer(cast(Any, None), cast(Any, None))
        viewers.waiting.add(viewer)
        viewers.chosen.set_result(viewer)
        viewers.unfinished("ended")
        return viewers.failure

    assert asyncio.run(main()) is None


@WAYS
def test_a_handshake_still_open_at_the_end_is_named(button: bool) -> None:
    opener = _stays(b"RFB 003.889\n\x02")
    local, failure = _both_ends(Device().connect, opener, button, accept_seconds=0.3)
    assert local == "handshake_failed"  # a viewer waits for its person's password: not "nothing connected"
    assert failure is not None
    assert failure.result() == {"step": "password", "reason": "timeout"}


def _stays(sent: bytes) -> vnc.Opener:
    """A viewer that sends `sent` and then nothing until it is closed."""

    def opener(port: int) -> str:
        async def view() -> None:
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(sent)
            await _until_closed(reader)
            writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    return opener


def test_without_a_viewer_of_the_tool_the_person_keeps_the_whole_time_after_a_refusal() -> None:
    got: list[bytes] = []

    def opener(port: int) -> None:  # the person starts the viewer and types the password, first a wrong one
        async def view() -> None:
            got.append(await _handshake(port, b"RFB 003.008\n", "Wr0ngPw1"))
            await asyncio.sleep(0.3)
            got.append(await _handshake(port, b"RFB 003.008\n"))

        VIEWS.append(asyncio.ensure_future(view()))

    assert _bridged(Device().connect, opener, retry_seconds=0.05) == ("peer_closed", None)
    assert got == [FAILED, OK + b"hello"]


def test_the_result_names_the_refusal_not_a_later_look() -> None:
    async def main() -> vnc.Failed | None:
        viewers = vnc.Viewers(lambda viewer: vnc.admit(viewer, PASSWORD))
        looks = (("security_type", "closed"), ("version", "timeout"), ("password", "ended"))
        for failure in (("version", "closed"), ("version", "refused", "RFB 004.001"), *looks):
            viewers.note(vnc.Failed(*failure))
        return viewers.failure

    failure = asyncio.run(main())
    assert failure is not None
    assert failure.result() == {"step": "version", "reason": "refused", "received": "RFB 004.001"}


def test_the_command_names_the_failed_handshake_in_its_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(vnc, "bridge", partial(vnc.bridge, retry_seconds=0.05))
    _answers(monkeypatch, OFFER, {"step": "done", "reason": "closed"})
    got: list[bytes] = []
    speaks = _speaks(got, b"RFB 004.001\n")
    monkeypatch.setattr(vnc, "open_viewer", lambda port, password: speaks(port))
    monkeypatch.setattr(vnc, "websocket_connect", Device().connect)
    taken = vnc.command(cast(Any, PAIRED_AGENT), _args(session=uuid7()), cast(Any, None))
    assert taken["local"] == "handshake_failed"
    assert taken["handshake"] == {"step": "version", "reason": "refused", "received": "RFB 004.001"}
    _no_secret(taken)
    assert PASSWORD not in capsys.readouterr().err


def test_the_bridge_listens_on_the_loopback_and_ends_without_a_viewer_or_a_partner() -> None:
    ports: list[int] = []

    def nobody(port: int) -> None:
        ports.append(port)

    assert _bridge(_silent_after_paired, nobody, accept_seconds=0.05) == "not_opened"
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", ports[0]), timeout=1)  # the port is closed again

    @contextlib.asynccontextmanager
    async def silent(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> str:
                await asyncio.sleep(3600)
                return ""

        yield Socket()

    @contextlib.asynccontextmanager
    async def other(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> str:
                return '{"type":"other"}'

        yield Socket()

    @contextlib.asynccontextmanager
    async def closed(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> str:
                raise SocketClosed

        yield Socket()

    # the person's viewer answered the password while the tool waited for the device: closed without a result
    seen: list[bytes] = []
    assert _bridge(silent, viewer(seen), pair_seconds=0.3) == "unpaired"
    assert seen == [b""]
    for connect in (other, closed):
        assert _bridge(connect, nobody) == "unpaired"
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", ports[-1]), timeout=1)


def test_a_device_server_of_3_8_or_later_with_vnc_authentication_among_its_types_is_joined() -> None:
    cases = (
        (Device(version=b"RFB 003.889\n"), b""),
        (Device(types=bytes([3, 30, 2, 1])), b""),
        (Device(ok_tail=b"early"), b"early"),  # bytes after the security result in the same record reach the viewer
    )
    for device, tail in cases:
        seen: list[bytes] = []
        assert _bridge(device.connect, viewer(seen)) == "peer_closed"
        assert seen == [OK + tail + b"hello"]
        assert device.authenticated


@contextlib.asynccontextmanager
async def _closed_after_paired(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
    class Socket:
        said = False

        async def recv(self) -> str:
            if self.said:
                raise SocketClosed
            self.said = True
            return vnc.PAIRED

    yield Socket()


@contextlib.asynccontextmanager
async def _silent_after_paired(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
    class Socket:
        said = False

        async def recv(self) -> str:
            if self.said:
                await asyncio.sleep(3600)
            self.said = True
            return vnc.PAIRED

    yield Socket()


@contextlib.asynccontextmanager
async def _text_after_paired(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
    class Socket:
        said = False

        async def recv(self) -> str:
            if self.said:
                return "not a record"  # a record that does not open
            self.said = True
            return vnc.PAIRED

    yield Socket()


@pytest.mark.parametrize(
    "connect",
    [
        _text_after_paired,  # a record that does not open
        _closed_after_paired,  # the hub closed the tunnel
        Device(version=b"").connect,  # the device closed its end
        Device(version=vnc.RFB_VERSION + b"more").connect,  # the server says more than its version
    ],
)
def test_a_device_stream_that_ends_while_the_person_types_ends_the_bridge_at_once(connect: Any) -> None:
    ports: list[int] = []

    def nobody(port: int) -> None:
        ports.append(port)

    assert _bridge(connect, nobody, accept_seconds=30) == "refused"  # not `not_opened` after the wait for a viewer
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", ports[0]), timeout=1)  # the port is closed again
    device = getattr(connect, "__self__", None)
    if device is not None:
        assert device.received == []


@pytest.mark.parametrize(
    ("connect", "sent"),
    [
        (Device(password="Other123").connect, 3),  # the device does not accept the password
        (Device(version=b"RFB 003.007\n").connect, 0),
        (Device(version=b"no rfb here\n").connect, 0),
        (Device(types=bytes([1, 30])).connect, 1),  # no VNC authentication
        (Device(types=bytes([0])).connect, 1),
        (Device(close_at=1).connect, 1),  # the device closed its end
        (_silent_after_paired, 0),
    ],
)
def test_a_device_server_that_refuses_the_tools_handshake_is_refused_to_the_viewer(connect: Any, sent: int) -> None:
    seen: list[bytes] = []
    device = getattr(connect, "__self__", None)
    assert _bridge(connect, viewer(seen), pair_seconds=0.3) == "refused"
    assert seen == [UNREACHABLE]  # the viewer's answer was right: not "password refused"
    if device is not None:
        assert len(device.received) == sent
        assert not device.authenticated


def _hand_over(connect: Any, opener: vnc.Opener, **options: Any) -> str:
    return _handed_over(connect, opener, **options)[0]


def _handed_over(connect: Any, opener: vnc.Opener, **options: Any) -> tuple[str, vnc.Failed | None]:
    request = uuid7()

    async def main() -> tuple[str, vnc.Failed | None]:
        VIEWS.clear()
        url = "ws://hub.test/v1/vnc/" + request
        result = await vnc.hand_over(url, {}, KEY, request, opener=opener, connect=connect, **options)
        await asyncio.gather(*VIEWS)  # the viewers saw the end too
        return result

    return asyncio.run(main())


def test_the_buttons_bridge_lets_the_device_decide_the_password_the_person_types() -> None:
    """ADR-106 section 3a: the helper does not know the one-time password; it passes the device's challenge to the
    viewer and the viewer's answer to the device."""
    device, seen = Device(), list[bytes]()
    assert _hand_over(device.connect, viewer(seen)) == "peer_closed"
    assert seen == [OK + b"hello"]
    assert device.authenticated
    assert device.received[3:] == [b"\x01"]  # the viewer's ClientInit, through the tunnel
    wrong, seen = Device(), []
    assert _hand_over(wrong.connect, viewer(seen, "Wr0ngPw1")) == "password"
    assert seen == [FAILED]  # the viewer says that the password was refused
    assert not wrong.authenticated


def test_the_buttons_bridge_joins_the_first_answer_and_closes_the_others() -> None:
    got: dict[str, bytes] = {}

    def opener(port: int) -> str:
        async def silent() -> None:  # connects first and never answers the challenge
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            writer.write(await reader.readexactly(12))
            await reader.readexactly(2)
            writer.write(bytes([vnc.VNC_AUTH]))
            got["silent"] = await _until_closed(reader)
            writer.close()

        async def person() -> None:
            await asyncio.sleep(0.2)
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            got["person"] = await rfb_viewer(reader, writer, PASSWORD)
            writer.close()

        VIEWS.extend(asyncio.ensure_future(view()) for view in (silent, person))
        return "viewer-double"

    assert _hand_over(Device().connect, opener) == "peer_closed"
    assert len(got["silent"]) == vnc.CHALLENGE_BYTES  # the challenge, then the end
    assert got["person"] == OK + b"hello"


@pytest.mark.parametrize(
    ("connect", "local"),
    [
        (Device(paired='{"type":"other"}').connect, "unpaired"),
        (Device(version=b"RFB 003.007\n").connect, "refused"),
        (Device(types=bytes([1, 30])).connect, "refused"),
        (Device(close_at=2).connect, "refused"),  # the device closed its end instead of a challenge
        (_silent_after_paired, "refused"),
    ],
)
def test_the_buttons_bridge_starts_no_viewer_without_the_devices_challenge(connect: Any, local: str) -> None:
    ports: list[int] = []

    def nobody(port: int) -> None:
        ports.append(port)

    assert _hand_over(connect, nobody, pair_seconds=0.3) == local
    assert ports == []


@pytest.mark.parametrize("answered", [False, True])
def test_the_buttons_bridge_ends_when_the_device_goes_after_its_challenge(answered: bool) -> None:
    """The stream ends while the person types (`answered` false) or instead of the security result (true)."""

    @contextlib.asynccontextmanager
    async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        async with Device().connect(url, headers) as inner:

            class Socket:
                received = 0
                sent = 0
                answer = asyncio.Event()

                async def recv(self) -> Any:
                    self.received += 1
                    if self.received <= 4:  # paired, the version, the security types, the challenge
                        return await inner.recv()
                    if answered:
                        await self.answer.wait()
                    raise SocketClosed

                async def send(self, record: bytes) -> None:
                    self.sent += 1
                    if self.sent == 3:
                        self.answer.set()

                    await inner.send(record)

            yield Socket()

    seen: list[bytes] = []
    if answered:
        assert _hand_over(connect, viewer(seen)) == "refused"
        assert seen == [UNREACHABLE]
    else:
        assert _hand_over(connect, lambda port: None) == "refused"


def test_the_buttons_bridge_waits_for_a_viewer_only_so_long() -> None:
    assert _hand_over(Device().connect, lambda port: None, accept_seconds=0.05) == "not_opened"


def test_the_tunnel_is_read_while_the_person_types_so_the_hubs_pings_are_answered() -> None:
    """The hub pings the tool's own WebSocket client, which answers a ping only while it is read, behind the first
    message of the device; the person answers the password only once three pings in a row got their pong, and is joined.
    A tunnel not read meanwhile answers none: the person never types, and the bridge ends `not_opened`."""
    device = Device()
    request = uuid7()
    seen: list[bytes] = []
    tunnel: asyncio.Queue[ServerConnection] = asyncio.Queue()

    async def hub(connection: ServerConnection) -> None:
        async with device.connect("ws://hub.test/v1/vnc/" + request, {}) as end:

            async def down() -> None:
                with contextlib.suppress(ConnectionClosed):
                    await connection.send(await end.recv())
                    tunnel.put_nowait(connection)  # paired: from here on the bridge waits for the password
                    while True:
                        await connection.send(await end.recv())

            downstream = asyncio.ensure_future(down())
            try:
                async for record in connection:
                    await end.send(record)
            finally:
                downstream.cancel()

    def typing(port: int) -> str:
        async def view() -> None:
            connection = await tunnel.get()
            for _ in range(3):
                await (await connection.ping())
            reader, writer = await asyncio.open_connection(vnc.HOST, port)
            try:
                seen.append(await rfb_viewer(reader, writer, PASSWORD))
            finally:
                writer.close()

        VIEWS.append(asyncio.ensure_future(view()))
        return "viewer-double"

    async def main() -> str:
        VIEWS.clear()
        async with serve(hub, vnc.HOST, 0, ping_interval=None) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            url = f"ws://{vnc.HOST}:{port}/v1/vnc/{request}"
            result, _failure = await vnc.bridge(
                url, {}, KEY, request, PASSWORD, opener=typing, connect=websocket_connect, accept_seconds=30.0
            )
            await asyncio.gather(*VIEWS)
            return result

    assert asyncio.run(main()) == "peer_closed"
    assert seen == [OK + b"hello"]
    assert device.authenticated


def test_the_client_upgrade_is_signed_and_needs_a_direct_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AgentClient.__new__(AgentClient)

    def sign(method: str, target: str, body: bytes) -> Any:
        return SimpleNamespace(headers={"Agent-Key": f"{method} {target}"})

    signer = SimpleNamespace(sign=sign)
    client._client = cast(Any, SimpleNamespace(signer=signer, origin=SimpleNamespace(ws_base_url="wss://hub.example")))
    monkeypatch.setattr("agent_platform.hub.relay.relay_path", lambda: None)
    assert client.upgrade("/v1/vnc/x") == ("wss://hub.example/v1/vnc/x", {"Agent-Key": "GET /v1/vnc/x"})
    monkeypatch.setattr("agent_platform.hub.relay.relay_path", lambda: "/run/relay.sock")
    with pytest.raises(PlatformError) as refused:
        client.upgrade("/v1/vnc/x")
    assert refused.value.code == "not_in_session"


@pytest.mark.parametrize(
    ("body", "valid"),
    [
        (OFFER, True),
        ({"step": "done", "reason": "idle"}, True),
        ({**OFFER, "port": 5900}, False),
        ({**OFFER, "password": "short"}, False),
        ({**OFFER, "key": "x"}, False),
        ({**OFFER, "idle_seconds": 0}, False),
        ({**OFFER, "idle_seconds": True}, False),
        ({**OFFER, "idle_seconds": "120"}, False),
        ({"step": "done", "reason": "solved"}, False),
        ({"step": "failed", "code": "no_screen"}, True),
    ],
)
def test_the_responses_of_vnc_open_are_checked(body: dict[str, Any], valid: bool) -> None:
    assert (devicereq.response_body("vnc.open", body) is not None) == valid


@pytest.mark.parametrize(
    ("body", "valid"),
    [(NEEDS_HUMAN, True), ({"step": "needs_human", "vnc_available": 1}, False), ({"step": "needs_human"}, False)],
)
def test_needs_human_is_a_login_step(body: dict[str, Any], valid: bool) -> None:
    assert (devicereq.response_body("claude.login", body) is not None) == valid
