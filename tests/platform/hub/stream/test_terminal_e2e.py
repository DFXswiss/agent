"""E2E of the person's terminal on a session's pane (KONZEPT E-56, ADR-544, acceptance 1 and 2): the whole path with
real programs - the person's OpenSSH client in a pseudo terminal, the agent tool's loopback bridge
(`agent_platform.terminal.bridge`, its own WebSocket client), the real hub app on uvicorn with its terminal routes and
relay, the runner's device end (`agent_runner.terminal.requests.serve`, `websockets`), the guest helper
(`agent_guest.attach`: `hostkey`, one `sshd -i` per connection, the forced `tmux attach`), a real tmux server and a
curses program in its pane that stands in for Claude Code's TUI.

Shown: the screen arrives, every key arrives, a resize reaches the program, a detach (`Ctrl-b d`) ends the connection
and the program goes on, a second connection attaches again, a reader sees the screen but its keys are not taken and
its size does not count, a person without a right on the task is refused by the hub and nothing is started in the VM.
The time from a key to its echo is measured through this path and written to `terminal-latency.json` in the test's
directory (printed as well).

Needs root (sshd and the forced command run as root, as in the guest VM), OpenSSH's `sshd`, `ssh`, `ssh-keygen` and
tmux: it runs where the platform's Linux tests run as root, and is skipped elsewhere. Only the Lima shell between the
runner and the VM is left out: the runner's `spawn` runs the guest helper on this machine.
"""

from __future__ import annotations

import asyncio
import fcntl
import io
import json
import os
import pty
import re
import select
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_platform import terminal
from agent_platform.wsclient import connect as tool_connect
from agent_runner.sync.ws import websocket_connect
from agent_runner.terminal import requests as device_end
from agent_runner.vnc.tunnel import new_key
from tests.platform.hub.conftest import HubHarness, SigningKey
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers

SRC = Path(__file__).resolve().parents[4] / "src"
NEEDED = ("sshd", "ssh", "ssh-keygen", "tmux")
REAL = sys.platform.startswith("linux") and os.geteuid() == 0 and all(shutil.which(name) for name in NEEDED)
pytestmark = [
    pytest.mark.linux,
    pytest.mark.timing,  # it asserts a bound on the time from a key to its echo (CONTRIBUTING: `timing`)
    pytest.mark.skipif(not REAL, reason="needs root, sshd, ssh, ssh-keygen and tmux"),
]

TUI = r"""
import curses, sys
def main(window):
    curses.raw()
    window.keypad(True)
    typed = []
    while True:
        rows, cols = window.getmaxyx()
        window.erase()
        window.addstr(0, 0, f"TUI size={cols}x{rows}")
        window.addstr(1, 0, "typed:" + "".join(typed)[-60:])
        window.refresh()
        key = window.getch()
        if key == curses.KEY_RESIZE:
            continue
        typed.append(chr(key) if 32 <= key < 127 else f"<{key}>")
curses.wrapper(main)
"""


@dataclass
class Guest:
    """The guest side on this machine: the helper's paths, the tmux server and the session's pane."""

    root: Path
    session: str
    wrapper: Path
    socket: Path
    run: Path

    def tmux(self, *args: str) -> str:
        done = subprocess.run(["tmux", "-S", str(self.socket), *args], capture_output=True, text=True, check=False)
        return done.stdout

    def pane(self) -> str:
        """What the pane shows (read by the test only, to check that keys arrived)."""
        return self.tmux("capture-pane", "-p", "-t", f"=s-{self.session}:")

    def size(self) -> str:
        return self.tmux(
            "display-message", "-p", "-t", f"=s-{self.session}:", "#{window_width}x#{window_height}"
        ).strip()


@pytest.fixture
def guest(tmp_path: Path) -> Any:
    session = str(uuid7())
    root = tmp_path / "guest"
    root.mkdir(mode=0o755)
    socket = root / "tmux.sock"
    wrapper = root / "agent-guest-attach.sh"
    # sshd trusts an authorized-keys file only on a path no other account may write (StrictModes): not below /tmp
    run = Path("/run") / f"agent-attach-test-{session}"
    # the helper as root runs it in the VM (`agent-guest-attach.sh`), with this test's paths
    main = root / "attach_main.py"
    main.write_text(
        "import sys\n"
        f"sys.path.insert(0, {json.dumps(str(SRC))})\n"
        "from agent_guest import attach\n"
        f"attach.WRAPPER = {json.dumps(str(wrapper))}\n"
        f"attach.HOST_KEY = {json.dumps(str(root / 'host' / 'key'))}\n"
        f"attach.RUN_DIR = {json.dumps(str(run))}\n"
        f"attach.SOCKET = {json.dumps(str(socket))}\n"
        "sys.exit(attach.main(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} -I {main} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    program = root / "tui.py"
    program.write_text(TUI, encoding="utf-8")
    started = subprocess.run(
        # without LINES and COLUMNS of the test's environment: curses follows the pane's size, as Claude Code does
        ["tmux", "-S", str(socket), "new-session", "-d", "-s", f"s-{session}", "-x", "160", "-y", "48",
         "env", "-u", "LINES", "-u", "COLUMNS", sys.executable, str(program)],
        check=False,
    )  # fmt: skip
    assert started.returncode == 0
    yield Guest(root, session, wrapper, socket, run)
    subprocess.run(["tmux", "-S", str(socket), "kill-server"], capture_output=True, check=False)
    shutil.rmtree(run, ignore_errors=True)


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk.build(world)


def _key(actor: Actor, desk: Desk | None = None) -> SigningKey:
    found = desk.client(actor).key if desk is not None else actor.browser.key
    assert found is not None
    return found


def _request(desk: Desk, user: Actor, session: str, window: str, public: str) -> str:
    body = {"session": session, "window": window, "public_key": public}
    envelope = desk.request(user, desk.scene.device, "terminal.attach", body=body)
    response = user.browser.post("/v1/device-requests", json={"envelope": envelope, "slot": window})
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


@dataclass
class Driver:
    """The person at the terminal: `ssh` in a pseudo terminal of `rows` x `cols`, and what it did."""

    rows: int = 30
    cols: int = 100
    keys: str = "hello"
    measure: int = 0
    detach: bool = True
    screen: bytearray = field(default_factory=bytearray)
    latencies: list[float] = field(default_factory=list)
    resized: bool = False
    status: int | None = None
    thread: threading.Thread | None = None
    pid: int = 0
    fd: int = -1

    def start(self, argv: list[str]) -> None:
        self.pid, self.fd = pty.fork()
        if self.pid == 0:  # the child becomes ssh
            os.environ["TERM"] = "xterm-256color"
            os.execv(argv[0], argv)
        self._size(self.rows, self.cols)
        os.kill(self.pid, signal.SIGWINCH)  # ssh may have read the size before it was set
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _size(self, rows: int, cols: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self, seconds: float, until: Callable[[], bool] | None = None) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ready, _, _ = select.select([self.fd], [], [], 0.02)
            if ready:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                self.screen += chunk
                if until is not None and until():
                    return

    def _run(self) -> None:
        self._read(8, lambda: "size=" in plain(self.screen))
        for char in self.keys:
            os.write(self.fd, char.encode())
            self._read(0.3)
        for number in range(self.measure):
            typed = "abcdefghij"[number % 10].encode()
            seen = len(self.screen)
            began = time.perf_counter()
            os.write(self.fd, typed)
            self._read(5, lambda seen=seen: len(self.screen) > seen)  # type: ignore[misc]
            self.latencies.append(time.perf_counter() - began)
            self._read(0.05)
        self._size(40, 120)
        os.kill(self.pid, signal.SIGWINCH)
        self._read(1.5)
        self.resized = True
        if self.detach:
            os.write(self.fd, b"\x02d")
        self._read(10, lambda: False)
        _, status = os.waitpid(self.pid, 0)
        self.status = os.waitstatus_to_exitcode(status)


class Signer:
    def __init__(self, key: SigningKey, live: LiveHub) -> None:
        self.key, self.live = key, live

    def sign(self, method: str, path: str, body: bytes) -> Any:
        return SimpleNamespace(headers=signed_headers(self.key, self.live.clock, path, method))


def _flow(desk: Desk, live: LiveHub, request_id: str) -> Any:
    client = SimpleNamespace(
        signer=Signer(_key(desk.scene.device, desk), live),
        origin=SimpleNamespace(ws_base_url=f"ws://127.0.0.1:{live.port}"),
    )

    async def sleep(seconds: float) -> None:
        await asyncio.sleep(seconds)

    return SimpleNamespace(
        id=request_id,
        service=SimpleNamespace(sync=SimpleNamespace(client=client)),
        remaining=lambda: 600.0,
        context=SimpleNamespace(log=io.StringIO()),
        sleep=sleep,
    )


def _options(guest: Guest) -> device_end.TerminalOptions:
    async def spawn(_context: Any, _vm: str, argv: Any) -> Any:
        return await asyncio.create_subprocess_exec(
            str(guest.wrapper),
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

    return device_end.TerminalOptions(pair_wait=20, connect=websocket_connect, spawn=spawn)


def _connect(
    desk: Desk, live: LiveHub, guest: Guest, *, person: Actor, driver: Driver, directory: Path
) -> tuple[terminal.Joined, str, str]:
    """One connection: the request of `person`, the host key and the files of the tool, then the device end and the
    tool's bridge side by side, until both ended; `(the tool's end, the device's reason, request ID)`."""
    private, public = terminal.new_key()
    window = str(uuid7())
    request_id = _request(desk, person, guest.session, window, public)
    host = subprocess.run([str(guest.wrapper), "hostkey"], capture_output=True, text=True, check=True).stdout.strip()
    directory.mkdir(mode=0o700)
    (directory / "key").write_bytes(private)
    (directory / "key").chmod(0o600)
    (directory / "known_hosts").write_text(f"{terminal.ALIAS} {host}\n", encoding="ascii")
    key = new_key()
    path = f"/v1/sessions/{guest.session}/terminal/{request_id}"
    headers = signed_headers(_key(person), live.clock, path)

    async def both() -> tuple[terminal.Joined, str]:
        device = asyncio.ensure_future(
            device_end.serve(
                _flow(desk, live, request_id), guest.session, "vm", public_key=public, key=key, opts=_options(guest)
            )
        )
        await asyncio.sleep(0.2)
        joined = await terminal.bridge(
            f"ws://127.0.0.1:{live.port}{path}",
            headers,
            key,
            request_id,
            lambda port: driver.start(terminal.ssh_argv(shutil.which("ssh") or "ssh", port, directory)),
            connect=tool_connect,
            pair_seconds=20,
        )
        if driver.thread is not None:
            await asyncio.to_thread(driver.thread.join, 30)
        return joined, await asyncio.wait_for(device, 30)

    joined, reason = asyncio.run(both())
    return joined, reason, request_id


def test_the_window_is_a_real_tmux_attach_over_ssh(
    hub: HubHarness, live: LiveHub, desk: Desk, guest: Guest, tmp_path: Path
) -> None:
    writer, reader, stranger = desk.scene.writer, desk.scene.reader, desk.scene.stranger
    _task, session = desk.scene.start_session(desk.scene.device)
    with hub.pool.connection() as connection, connection.transaction():
        # the session of the scene is the guest's pane: the same ID
        connection.execute("UPDATE hub.session SET id = %s WHERE id = %s", (guest.session, session))

    # the person who may write: screen, keys, resize, detach - the program goes on
    first = Driver(measure=40)
    joined, reason, _request_id = _connect(desk, live, guest, person=writer, driver=first, directory=tmp_path / "first")
    assert joined == terminal.Joined("local_closed", "write")
    assert reason == "closed"
    assert first.status == 0  # detached
    shown = plain(first.screen)
    assert "TUI size=" in shown  # the screen arrived (tmux sends only what changes afterwards)
    assert "[detached (from session" in shown
    # the person's last size (120 x 40, one row for tmux's status line) reached the program, which drew it
    assert guest.size() == "120x39"
    assert "TUI size=120x39" in guest.pane()
    assert "typed:hello" in guest.pane()  # the keys arrived
    assert subprocess.run(["tmux", "-S", str(guest.socket), "has-session"], check=False).returncode == 0

    # again: a second connection attaches to the same program
    again = Driver(keys="again")
    joined, reason, _ = _connect(desk, live, guest, person=writer, driver=again, directory=tmp_path / "again")
    assert (joined.access, reason, again.status) == ("write", "closed", 0)
    assert "again" in guest.pane()

    # a reader sees the screen, but no key is taken and its size does not count
    before = guest.pane()
    size = guest.size()
    watcher = Driver(rows=20, cols=70, keys="nope")
    joined, reason, _ = _connect(desk, live, guest, person=reader, driver=watcher, directory=tmp_path / "reader")
    assert (joined.access, reason, watcher.status) == ("read", "closed", 0)
    assert "TUI size=" in plain(watcher.screen)
    assert guest.pane() == before
    assert guest.size() == size

    # a person without a right on the task: the device does not even get the request, and the hub refuses the
    # tunnel of somebody else's request; nothing starts in the VM
    _private, public = terminal.new_key()
    body = {"session": guest.session, "window": str(uuid7()), "public_key": public}
    envelope = desk.request(stranger, desk.scene.device, "terminal.attach", body=body)
    assert stranger.browser.post("/v1/device-requests", json={"envelope": envelope}).status_code == 403
    request_id = _request(desk, writer, guest.session, str(uuid7()), public)
    path = f"/v1/sessions/{guest.session}/terminal/{request_id}"

    async def refused() -> terminal.Joined:
        return await terminal.bridge(
            f"ws://127.0.0.1:{live.port}{path}",
            signed_headers(_key(stranger), live.clock, path),
            new_key(),
            request_id,
            lambda port: threading.Thread(target=_touch, args=(port,), daemon=True).start(),
            connect=tool_connect,
            pair_seconds=5,
        )

    assert asyncio.run(refused()) == terminal.Joined("refused")
    assert not any(guest.run.iterdir())  # every connection's directory is gone, none was made

    # the measured time from a key to its echo through the whole path
    latencies = sorted(first.latencies)
    assert len(latencies) == 40
    report = {
        "keys": len(latencies),
        "median_ms": round(statistics.median(latencies) * 1000, 1),
        "p95_ms": round(latencies[int(len(latencies) * 0.95) - 1] * 1000, 1),
        "max_ms": round(latencies[-1] * 1000, 1),
    }
    (tmp_path / "terminal-latency.json").write_text(json.dumps(report), encoding="utf-8")
    print(f"terminal latency (key to echo, {report['keys']} keys): {json.dumps(report)}")
    out = os.environ.get("TERMINAL_LATENCY_OUT")
    if out:
        Path(out).write_text(json.dumps(report), encoding="utf-8")
    assert report["median_ms"] < 1000


ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>78]")


def plain(screen: bytearray) -> str:
    """The text of what the terminal received, without its escape sequences (tmux moves the cursor over blanks)."""
    return ESCAPES.sub("", bytes(screen).decode("utf-8", "replace"))


def _touch(port: int) -> None:
    """A local connection that only opens and waits for the end (the bridge needs one before it asks the hub)."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as made:
        made.recv(1)
