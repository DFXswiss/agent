"""The person's terminal on the tmux pane of a cloud session: OpenSSH from this computer to the session's VM (KONZEPT
E-54, ADR-544). The window (`agent_platform.window`) uses it; nothing of the terminal is drawn, read or sent here.

`attach(...)` connects this terminal once:

1. A fresh Ed25519 key for this one connection (`cryptography`), kept in a private temporary directory (0700) only
   while the connection lasts; never stored, never sent but its public line.
2. `terminal.attach {session, window, public_key}` to the session's device (sealed to it, slot = the window: a
   reconnect of the same window replaces its former connection, other windows stay), and the answer
   `{step: "terminal", key, host_key}`: the tunnel key and the VM's SSH host key, which goes into a known-hosts file of
   that directory, so `ssh` accepts the VM and nothing else (`StrictHostKeyChecking yes`).
3. A listener on `127.0.0.1` only (a free port), the person's own `ssh` started on it (`ssh_argv`: no configuration
   file of the person, no agent, no forwarding, a terminal for the remote side, `TERM=xterm-256color` there), and its
   connection joined with the hub's tunnel (`GET /v1/sessions/{session}/terminal/{request}`, signed; the records of
   `agent_runner.vnc.tunnel`). The hub names the person's access in its pairing message; the device attaches
   read-only for `read`. No further local connection is accepted.
4. `ssh` draws on this terminal and takes every key, the resizes and the mouse itself: it is a real tmux client over
   SSH. The result is its exit status: 0 after a detach (`Ctrl-b d`), `GONE` when the session's pane ended, anything
   else (255) when the connection broke; and why the local side ended.

The hub and the device only pass on SSH's encrypted bytes; the screen and the keys exist only in the person's terminal
and in the VM.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_platform.account import Account
from agent_platform.devicereq import TERMINAL_KIND, Keys, finish, submit, wait
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_platform.hub import segment
from agent_platform.wsclient import HandshakeFailed
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.vnc.tunnel import CLIENT, Connect, SocketClosed, Tunnel, close_writer, splice

FEATURE = "terminal"
STEPS = frozenset({"terminal", "done", "failed"})
ENDED = frozenset({"done", "failed"})
HOST = "127.0.0.1"
ALIAS = "session.agent.dfx.swiss"
"""The name `ssh` knows the VM by (its host key is filed under it)."""
WAIT_S = 60
END_WAIT_S = 10
"""How long the window waits for the device's final answer after a connection ended, before it goes on."""
ACCEPT_SECONDS = 30.0
PAIR_SECONDS = 120.0
GONE = 3
"""The exit status of the forced command when the session's pane is not there (any more) (`agent_guest.attach`)."""
SSH = "/usr/bin/ssh"

Start = Callable[[Sequence[str]], Any]
"""Starts `ssh` with its arguments on this terminal (`subprocess.Popen`); tests replace it."""


def new_key() -> tuple[bytes, str]:
    """A fresh key of one connection: the private key in OpenSSH form and the public line `ssh-ed25519 <base64>`."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    return private, public.decode("ascii")


def ssh_argv(ssh: str, port: int, directory: Path) -> list[str]:
    """`ssh` to the local end of the tunnel with the key and the host key of `directory` (module docstring, 3)."""
    options = {
        "BatchMode": "yes",
        "IdentitiesOnly": "yes",
        "IdentityAgent": "none",
        "IdentityFile": str(directory / "key"),
        "UserKnownHostsFile": str(directory / "known_hosts"),
        "GlobalKnownHostsFile": "/dev/null",
        "StrictHostKeyChecking": "yes",
        "UpdateHostKeys": "no",
        "HostKeyAlias": ALIAS,
        "ControlMaster": "no",
        "ControlPath": "none",
        "ForwardAgent": "no",
        "ForwardX11": "no",
        "ClearAllForwardings": "yes",
        "ServerAliveInterval": "15",
        "ServerAliveCountMax": "4",
        "LogLevel": "ERROR",
    }
    argv = [ssh, "-F", "/dev/null", "-tt", "-p", str(port)]
    for name, value in options.items():
        argv += ["-o", f"{name}={value}"]
    return [*argv, f"root@{HOST}"]


def access_of(message: object) -> str | None:
    """The access the hub's pairing message names (`read` or `write`), None for any other message."""
    try:
        found = json.loads(message) if isinstance(message, str) else None
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("type") != "paired":
        return None
    access = found.get("access")
    return access if access in ("read", "write") else None


@dataclass
class Joined:
    """The local side of one connection: why it ended and the access the hub named (None before the pairing)."""

    reason: str
    access: str | None = None


async def bridge(
    url: str,
    headers: Mapping[str, str],
    key: bytes,
    request_id: str,
    start: Callable[[int], Any],
    *,
    connect: Connect = websocket_connect,
    accept_seconds: float = ACCEPT_SECONDS,
    pair_seconds: float = PAIR_SECONDS,
) -> Joined:
    """Listen on the loopback, start `ssh` on the port (`start`) and join its connection with the tunnel (module
    docstring, 3): `not_opened` (ssh did not connect in time), `unpaired` (the device did not join), `refused` (no
    access named), or the end of `splice`."""
    accepted: asyncio.Queue[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = asyncio.Queue()
    taken: list[bool] = []

    async def arrive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if accepted.empty() and not taken:
            accepted.put_nowait((reader, writer))
            return
        await close_writer(writer)  # one connection per request

    server = await asyncio.start_server(arrive, HOST, 0)
    start(int(server.sockets[0].getsockname()[1]))
    try:
        reader, writer = await asyncio.wait_for(accepted.get(), accept_seconds)
    except TimeoutError:
        return Joined("not_opened")
    finally:
        server.close()
    taken.append(True)
    try:
        async with connect(url, dict(headers)) as socket:
            return await _paired(socket, reader, writer, Tunnel(key, request_id, CLIENT), pair_seconds)
    except HandshakeFailed:
        return Joined("refused")  # the hub refused this end: no right on the session's task, or it ended
    except SocketClosed:
        return Joined("socket_closed")  # the hub closed the tunnel before the pairing (the request expired)
    except (OSError, TimeoutError):
        return Joined("unreachable")
    finally:
        await close_writer(writer)


async def _paired(
    socket: Any, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tunnel: Tunnel, pair_seconds: float
) -> Joined:
    """The hub's pairing message, then `ssh`'s connection joined with the tunnel: `unpaired` (the device did not
    join in time), `refused` (no access named) or the end of `splice` with the access."""
    try:
        message = await asyncio.wait_for(socket.recv(), pair_seconds)
    except TimeoutError:
        return Joined("unpaired")
    access = access_of(message)
    if access is None:
        return Joined("refused")
    return Joined(await splice(reader, writer, socket, tunnel), access)


def device_features(account: Account, device: str) -> frozenset[str]:
    """The features the device announced (`GET /v1/me/devices`); none for a device that is not listed."""
    found: set[str] = set()
    for row in rows_of(account.call("GET", "/v1/me/devices"), "devices"):
        features = row.get("features")
        if row.get("device_id") == device and isinstance(features, list):
            found.update(str(item) for item in features)
    return frozenset(found)


@dataclass
class Attached:
    """One connection of the window: the request, the device's final answer (when it came), the local side and
    `ssh`'s exit status (None when `ssh` never ran)."""

    request_id: str
    local: Joined
    status: int | None
    ended: dict[str, Any] | None = None


def attach(
    account: Account,
    session: str,
    window: str,
    target: tuple[str, Keys],
    *,
    start: Start = subprocess.Popen,
    connect: Connect | None = None,
    ssh: str = SSH,
    wait_seconds: int = WAIT_S,
) -> Attached:
    """Connect this terminal to the session's pane once (module docstring); `device_request_failed` when the device
    refuses (`no_terminal`: the session's pane is not on that device, for one)."""
    private, public = new_key()
    prepared = submit(
        account, target, TERMINAL_KIND, {"session": session, "window": window, "public_key": public}, slot=window
    )
    found = wait(account, prepared, wait_seconds, STEPS)
    if found["step"] != "terminal":
        reason = "unanswered" if found["step"] != "done" else "ended"
        return Attached(str(prepared["id"]), Joined(reason), None, finish(prepared, found))
    key = b64u_decode(found["key"], 32)
    with tempfile.TemporaryDirectory(prefix="dfx-terminal-") as name:
        directory = Path(name)
        os.chmod(directory, 0o700)
        handle = os.open(directory / "key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as written:
            written.write(private)
        (directory / "known_hosts").write_text(f"{ALIAS} {found['host_key']}\n", encoding="ascii")
        url, headers = account.upgrade(f"/v1/sessions/{segment(session)}/terminal/{segment(prepared['id'])}")
        started: list[Any] = []
        joined = asyncio.run(
            bridge(
                url,
                headers,
                key,
                str(prepared["id"]),
                lambda port: started.append(start(ssh_argv(ssh, port, directory))),
                connect=connect or websocket_connect,
            )
        )
        status = _end_ssh(started[0]) if started else None
    ended: dict[str, Any] | None = None
    with contextlib.suppress(PlatformError):  # the device's final word is only reported; a hub away changes nothing
        ended = finish(prepared, wait(account, prepared, END_WAIT_S, ENDED))
    return Attached(str(prepared["id"]), joined, status, ended)


def _end_ssh(process: Any) -> int:
    """`ssh`'s exit status; a `ssh` that still runs after its connection ended (it waits for the server's answer that
    no longer comes) is ended."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        return int(process.wait(timeout=5))
    process.terminate()
    return int(process.wait())
