"""The person's terminal on the tmux pane of a cloud session: OpenSSH from this computer to the session's VM (KONZEPT
E-56, ADR-544). The window (`agent_platform.window`) uses it; nothing of the terminal is drawn, stored or sent here (the
keys are only looked at for a dragged file or a pasted image, point 5).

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
   else when the connection broke (255) or `FAILED` when the tmux client in the VM failed (`agent_guest.attach.FAILED`)
   - the window then connects again; and why the local side ended.
5. Files into the window (ADR-544 section "Files into the window"): for a device that places files, `ssh` runs on a
   pseudo terminal of the window (`agent_platform.ptyrelay`) and the person's keys pass `windowfiles.Filter` on their
   way: a dragged file or a pasted image is uploaded as a prompt attachment and named in a follow-up of this
   connection's `terminal.attach` request, and the pane gets the file's path in the VM instead of the Mac path.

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

from agent_platform import refusals, windowfiles
from agent_platform.account import Account
from agent_platform.devicereq import TERMINAL_KIND, Keys, finish, submit, wait
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_platform.hub import segment
from agent_platform.ptyrelay import Relay
from agent_platform.vnc import ACCEPT_SECONDS, HOST, PAIR_SECONDS, join
from agent_platform.wsclient import HandshakeFailed
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.vnc.tunnel import CLIENT, Connect, SocketClosed, Tunnel

FEATURE = "terminal"
STEPS = frozenset({"terminal", "done", "failed"})
ENDED = frozenset({"done", "failed"})
ALIAS = "session.agent.dfx.swiss"
"""The name `ssh` knows the VM by (its host key is filed under it)."""
END_WAIT_S = 10
"""How long the window waits for the device's final answer after a connection ended, before it goes on."""
WAIT_S = 240
"""How long the tool waits for the device's `terminal` step: longer than the device may need to wake a suspended
session (`agent_runner.terminal.requests.WAKE_SECONDS`) and read the VM's host key (`HOST_KEY_SECONDS`), so a slow
wake is never cut off and asked for again."""
GONE = 3
"""The exit status of the forced command when the session's pane is not there (any more) (`agent_guest.attach`)."""
FAILED = 4
"""The exit status of the forced command when the tmux client failed while the pane is there (`agent_guest.attach`)."""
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
    docstring, 3; the local end of a device tunnel, `agent_platform.vnc.join`): `not_opened` (ssh did not connect in
    time), `unpaired` (the device did not join), `refused` (no access named, or the hub refused this end), or the end
    of `splice` with the access."""
    try:
        reason, access = await join(
            url,
            headers,
            Tunnel(key, request_id, CLIENT),
            start,
            access_of,
            mismatch="refused",
            connect=connect,
            accept_seconds=accept_seconds,
            pair_seconds=pair_seconds,
        )
    except HandshakeFailed:
        return Joined("refused")  # the hub refused this end: no right on the session's task, or it ended
    except SocketClosed:
        return Joined("socket_closed")  # the hub closed the tunnel before the pairing (the request expired)
    except (OSError, TimeoutError):
        return Joined("unreachable")
    return Joined(reason, access)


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


Pty = Callable[[Sequence[str], Callable[[bytes], bytes]], Any]
"""Starts `ssh` on a pseudo terminal of the window with the filter of the person's keys (`ptyrelay.Relay`)."""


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
    wg: str | None = None,
    pty: Pty | None = None,
) -> Attached:
    """Connect this terminal to the session's pane once (module docstring); `device_request_failed` when the device
    refuses (`no_terminal`: the session's pane is not on that device, for one). With `wg` (the task's workgroup, for a
    device that places files) a file dragged or an image pasted into the window reaches the session (module
    docstring, 5)."""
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

        def begin(port: int) -> None:
            argv = ssh_argv(ssh, port, directory)
            if wg is None:
                started.append(start(argv))
                return
            keys = windowfiles.Filter(windowfiles.Place(account, wg, session, target, str(prepared["id"])))
            relay = (pty or (lambda line, feed: Relay(line, feed, popen=start)))(argv, keys.feed)
            keys.say = relay.say
            started.append(relay)

        try:
            joined = asyncio.run(
                bridge(url, headers, key, str(prepared["id"]), begin, connect=connect or websocket_connect)
            )
        finally:
            # also when the bridge ends with an exception (Ctrl-C): `ssh` ends, and the window's own pseudo terminal
            # gives this terminal back (raw mode, threads, the resize handler)
            status = _end_ssh(started[0]) if started else None
    ended: dict[str, Any] | None = None
    try:
        ended = finish(prepared, wait(account, prepared, END_WAIT_S, ENDED))
    except PlatformError as error:  # the device's final word is only reported; a hub away changes nothing
        refusals.not_read("device_ended", error)
    return Attached(str(prepared["id"]), joined, status, ended)


def _end_ssh(process: Any) -> int:
    """`ssh`'s exit status; a `ssh` that still runs after its connection ended (it waits for the server's answer that
    no longer comes) is ended."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        return int(process.wait(timeout=5))
    process.terminate()
    return int(process.wait())
