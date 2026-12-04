"""The person's side of the terminal on a session's pane (KONZEPT E-56, ADR-544) against the hub double: the key of one
connection, `terminal.attach` sealed to the device with the window as its slot, the device's answer checked like every
response, the host key the only one `ssh` accepts, the loopback bridge with its one connection, the hub's pairing with
the person's access, and every way a connection ends locally. `ssh` and the device's tunnel end are doubles here; the
real ones run in `tests/platform/hub/stream/test_terminal_e2e.py`."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import socket
import subprocess
import threading
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization

from agent_platform import devicereq, terminal, vnc
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.errors import PlatformError
from agent_platform.wsclient import HandshakeFailed
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.vnc.tunnel import DEVICE, SocketClosed, Tunnel, new_key

from .conftest import Tool
from .fakes.relay import relay, respond
from .hubfake import HubFake, User
from .seeding import assign_device

KEY = new_key()
HOST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIGTvRroZ37hASF7Y9THWsZ/UWQivhM/BOGWIuavx/p5"
OFFER = {"step": "terminal", "key": b64u_encode(KEY), "host_key": HOST}
SESSION = "0193a000-0000-7000-8000-000000000001"


def paired(access: str = "write") -> str:
    return json.dumps({"type": "paired", "session": SESSION, "access": access})


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)


def account_of(tool: Tool) -> Account:
    return Context(tool.env, io.StringIO()).account(argparse.Namespace())


def target_of(account: Account, device: str) -> tuple[str, devicereq.Keys]:
    keys = devicereq.device_keys(account, device)
    assert keys is not None
    return device, keys


class Device:
    """The device's end of the tunnel: the pairing message, the server's first bytes and the end of its side; what the
    person's side sent; then the device's final answer."""

    def __init__(self, hub: HubFake, *, message: str | None = None, done: str | None = "closed") -> None:
        self.hub = hub
        self.message = paired() if message is None else message
        self.done = done
        """The device's final answer (None: a tunnel without a request of the hub double)."""
        self.received: list[bytes] = []
        self.urls: list[str] = []

    def connect(self, url: str, headers: Mapping[str, str]) -> Any:
        device = self
        request = url.rsplit("/", 1)[1]
        tunnel = Tunnel(KEY, request, DEVICE)
        self.urls.append(url)

        class Socket:
            def __init__(self) -> None:
                self.outgoing: list[Any] = [device.message, tunnel.seal(b"SSH-2.0-OpenSSH_9.6\r\n"), tunnel.seal(b"")]

            async def recv(self) -> Any:
                if not self.outgoing:
                    await asyncio.sleep(3600)
                while len(self.outgoing) == 1 and not device.received:
                    await asyncio.sleep(0.01)  # the server's side ends only after the client's line came through
                return self.outgoing.pop(0)

            async def send(self, record: bytes) -> None:
                device.received.append(tunnel.open(record))

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Any]:
            yield Socket()
            if device.done is not None:
                respond(device.hub, request, {"step": "done", "reason": device.done}, final=True)

        return opened()


class Ssh:
    """The person's `ssh` started by the tool: it connects to the port, sends its version and reads what the server
    sends until the server's side ends; `files` keeps what it found in its key and known-hosts files."""

    def __init__(self, status: int = 0, *, hangs: bool = False) -> None:
        self.status = status
        self.hangs = hangs
        self.argv: list[str] = []
        self.files: dict[str, str] = {}
        self.seen: list[bytes] = []
        self.terminated = False
        self.mode = ""

    def __call__(self, argv: Sequence[str]) -> Ssh:
        self.argv = list(argv)
        options = dict(argv[index + 1].split("=", 1) for index, word in enumerate(argv) if word == "-o")
        for name in ("IdentityFile", "UserKnownHostsFile"):
            self.files[name] = Path(options[name]).read_text(encoding="ascii")
        self.files["dir"] = str(Path(options["IdentityFile"]).parent)
        self.mode = oct(Path(options["IdentityFile"]).parent.stat().st_mode & 0o777)
        port = int(argv[argv.index("-p") + 1])

        def talk() -> None:
            with socket.create_connection((vnc.HOST, port), timeout=5) as made:
                made.sendall(b"SSH-2.0-OpenSSH_9.6 client\r\n")
                received = b""
                while chunk := made.recv(100):  # until the server's side ended (the device's close)
                    received += chunk
                self.seen.append(received)

        threading.Thread(target=talk, daemon=True).start()
        return self

    def wait(self, timeout: float | None = None) -> int:
        if self.hangs and not self.terminated:
            raise subprocess.TimeoutExpired("ssh", timeout or 0)
        return self.status

    def terminate(self) -> None:
        self.terminated = True


def test_one_connection_from_the_request_to_the_end(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    relay(hub).script["terminal.attach"] = [[(OFFER, False)]]
    peer = Device(hub)
    ssh = Ssh()
    window = uuid7()
    account_ = account_of(tool)
    target = target_of(account_, device)
    found = terminal.attach(account_, SESSION, window, target, start=ssh, connect=peer.connect, ssh="/bin/ssh")
    assert found.status == 0
    assert (found.local.reason, found.local.access) == ("peer_closed", "write")
    assert found.ended is not None
    assert (found.ended["step"], found.ended["reason"]) == ("done", "closed")
    stored = relay(hub).requests[found.request_id]
    assert stored["slot"] == window  # one connection per window
    assert len(peer.urls) == 1
    assert peer.urls[0].endswith(f"/v1/sessions/{SESSION}/terminal/{found.request_id}")
    assert peer.received == [b"SSH-2.0-OpenSSH_9.6 client\r\n"]
    assert ssh.seen == [b"SSH-2.0-OpenSSH_9.6\r\n"]
    # the key of this one connection and the VM's host key, the only one ssh accepts
    assert ssh.files["UserKnownHostsFile"] == f"{terminal.ALIAS} {HOST}\n"
    private = serialization.load_ssh_private_key(ssh.files["IdentityFile"].encode(), None)
    assert private.public_key() is not None
    assert ssh.argv[:6] == ["/bin/ssh", "-F", "/dev/null", "-tt", "-p", ssh.argv[5]]
    assert ssh.mode == "0o700"
    assert not Path(ssh.files["dir"]).exists()  # nothing of the connection stays on the computer


def test_the_answer_of_the_device_is_checked(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[({"step": "failed", "code": "no_terminal"}, True)]]
    with pytest.raises(PlatformError) as failed:
        terminal.attach(account_, SESSION, uuid7(), target, start=Ssh())
    assert (failed.value.code, failed.value.fields["failure"]) == ("device_request_failed", "no_terminal")
    relay(hub).script["terminal.attach"] = [[({"step": "done", "reason": "refused"}, True)]]
    ended = terminal.attach(account_, SESSION, uuid7(), target, start=Ssh())
    assert (ended.local.reason, ended.status) == ("ended", None)
    relay(hub).script["terminal.attach"] = [[]]  # the device does not answer in time
    quiet = terminal.attach(account_, SESSION, uuid7(), target, start=Ssh(), wait_seconds=0)
    assert quiet.local.reason == "unanswered"
    assert devicereq.response_body("terminal.attach", {**OFFER, "password": "x"}) is None
    assert devicereq.response_body("terminal.attach", {**OFFER, "host_key": "ssh-rsa AAAA"}) is None
    assert devicereq.response_body("terminal.attach", {"step": "done", "reason": "idle"}) is None


def test_a_device_whose_final_answer_does_not_come_changes_nothing(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[(OFFER, False)]]
    peer = Device(hub)
    real = devicereq.wait

    def lost(account: Any, prepared: Any, seconds: int, steps: Any) -> Any:
        if steps == terminal.ENDED:
            raise PlatformError("hub_unreachable")
        return real(account, prepared, seconds, steps)

    monkeypatch.setattr(terminal, "wait", lost)
    found = terminal.attach(account_, SESSION, uuid7(), target, start=Ssh(), connect=peer.connect)
    assert (found.status, found.ended) == (0, None)


def _bridge(connect: Any, start: Any, **options: Any) -> terminal.Joined:
    request = str(uuid7())

    async def main() -> terminal.Joined:
        return await terminal.bridge(f"ws://hub.test/{request}", {}, KEY, request, start, connect=connect, **options)

    return asyncio.run(main())


def _connecting(port: int) -> None:
    async def go() -> None:
        reader, writer = await asyncio.open_connection(vnc.HOST, port)
        TALKS.append((reader, writer))

    TASKS.append(asyncio.ensure_future(go()))


TALKS: list[Any] = []
TASKS: list[Any] = []


async def _raise(error: BaseException) -> None:
    raise error


def test_the_local_side_names_why_it_ended(hub: HubFake) -> None:
    assert _bridge(Device(hub, done=None).connect, lambda _port: None, accept_seconds=0.05) == terminal.Joined(
        "not_opened"
    )

    @contextlib.asynccontextmanager
    async def silent(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> Any:
                await asyncio.sleep(3600)

        yield Socket()

    assert _bridge(silent, _connecting, pair_seconds=0.05) == terminal.Joined("unpaired")
    for message in ('{"type":"paired"}', "nope", '{"type":"paired","access":"admin"}'):
        assert _bridge(Device(hub, message=message, done=None).connect, _connecting) == terminal.Joined("refused")
    for error, reason in (
        (HandshakeFailed(403), "refused"),
        (SocketClosed(), "socket_closed"),
        (OSError("down"), "unreachable"),
        (TimeoutError(), "unreachable"),
    ):

        @contextlib.asynccontextmanager
        async def failing(url: str, headers: Mapping[str, str], error: BaseException = error) -> AsyncIterator[Any]:
            await _raise(error)
            yield  # never reached: entering the connection raised

        assert _bridge(failing, _connecting) == terminal.Joined(reason)


def test_only_the_first_local_connection_is_taken(hub: HubFake) -> None:
    """The listener closes with the first connection; a second one in the same instant is closed at once."""
    second: list[object] = []

    def two(port: int) -> None:
        async def go() -> None:
            first, again = await asyncio.gather(
                asyncio.open_connection(vnc.HOST, port), asyncio.open_connection(vnc.HOST, port)
            )
            TALKS.append(first)
            try:
                second.append(await again[0].read(10))
            except OSError as error:
                second.append(type(error))

        TASKS.append(asyncio.ensure_future(go()))

    @contextlib.asynccontextmanager
    async def waiting(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> Any:
                await asyncio.sleep(0.2)
                return "no"

        yield Socket()

    assert _bridge(waiting, two) == terminal.Joined("refused")
    assert second in ([b""], [ConnectionResetError])


def test_the_device_features_name_the_terminal(tool: Tool, hub: HubFake) -> None:
    class Account_:
        def call(self, method: str, path: str) -> Any:
            assert (method, path) == ("GET", "/v1/me/devices")
            return {
                "devices": [
                    {"device_id": "a", "features": ["vnc", "terminal"]},
                    {"device_id": "a", "features": None},
                    {"device_id": "b", "features": ["terminal"]},
                ]
            }

    assert terminal.device_features(Account_(), "a") == frozenset({"vnc", "terminal"})  # type: ignore[arg-type]
    assert terminal.device_features(Account_(), "c") == frozenset()  # type: ignore[arg-type]


def test_the_key_the_arguments_and_the_access() -> None:
    private, public = terminal.new_key()
    assert devicereq.SSH_KEY_RE.fullmatch(public)
    assert private.startswith(b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----")
    argv = terminal.ssh_argv("/usr/bin/ssh", 4022, Path("/d"))
    assert argv[:6] == ["/usr/bin/ssh", "-F", "/dev/null", "-tt", "-p", "4022"]
    options = dict(argv[index + 1].split("=", 1) for index, word in enumerate(argv) if word == "-o")
    assert options["StrictHostKeyChecking"] == "yes"
    assert options["HostKeyAlias"] == terminal.ALIAS
    assert options["IdentitiesOnly"] == options["BatchMode"] == "yes"
    assert options["ForwardAgent"] == options["ForwardX11"] == "no"
    assert options["IdentityFile"] == "/d/key"
    assert options["UserKnownHostsFile"] == "/d/known_hosts"
    assert argv[-1] == "root@127.0.0.1"
    assert terminal.access_of(paired("read")) == "read"
    for message in (b"x", "[]", '{"type":"other","access":"write"}', "{", paired("admin")):
        assert terminal.access_of(message) is None


def test_an_ssh_that_does_not_end_is_ended() -> None:
    stuck = Ssh(status=255, hangs=True)
    assert terminal._end_ssh(stuck) == 255
    assert stuck.terminated
