"""E2E of the person's terminal on a session's pane (KONZEPT E-56, ADR-544, acceptance 1 and 2): the whole path with
real programs - the person's OpenSSH client in a pseudo terminal, the agent tool's loopback bridge
(`agent_platform.terminal.bridge`, its own WebSocket client), the real hub app on uvicorn with its terminal routes and
relay, the runner's device end (`agent_runner.terminal.requests.serve`, `websockets`), the guest helper
(`agent_guest.attach`: `hostkey`, one `sshd -i` per connection, the forced `tmux attach`), a real tmux server and a
curses program in its pane that stands in for Claude Code's TUI.

Shown: the screen arrives, every key arrives, a resize reaches the program, a detach (`Ctrl-b d`) ends the connection
and the program goes on, a second connection attaches again, a reader sees the screen but its keys are not taken and
its size does not count, a person without a right on the task is refused by the hub and nothing is started in the VM.
A screenshot dragged into the window (ADR-544 section "Files into the window") goes through the window's own pseudo
terminal and the filter of its keys, the hub's attachment routes and a follow-up of the connection's request to the
device, and reaches the program in the pane as the path of a byte-identical file in the session's workspace.
The time from a key to its echo is measured through this path and written to `terminal-latency.json` in the test's
directory (printed as well); no test judges it (ADR-3753).

Needs root (sshd and the forced command run as root, as in the guest VM), OpenSSH's `sshd`, `ssh`, `ssh-keygen` and
tmux: it runs where the platform's Linux tests run as root, and is skipped elsewhere. Only the Lima shell between the
runner and the VM is left out: the runner's `spawn` runs the guest helper on this machine.
"""

from __future__ import annotations

import asyncio
import contextlib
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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import files as guest_files
from agent_hub.crypto.ids import uuid7
from agent_platform import attachments, ptyrelay, terminal, windowfiles
from agent_platform.wsclient import connect as tool_connect
from agent_runner.crypto import attachment as runner_attachment
from agent_runner.prompts import attachments as prompt_attachments
from agent_runner.prompts.attachments import AttachmentFetcher, workspace_name
from agent_runner.requests.service import Flow, FollowUp, Incoming, RequestService
from agent_runner.sync.ws import websocket_connect
from agent_runner.terminal import attached
from agent_runner.terminal import requests as device_end
from agent_runner.vnc.tunnel import new_key
from tests.platform.hub.conftest import HubHarness, SigningKey
from tests.platform.hub.contexts.support import WK
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers

SRC = Path(__file__).resolve().parents[4] / "src"
NEEDED = ("sshd", "ssh", "ssh-keygen", "tmux")
REAL = sys.platform.startswith("linux") and os.geteuid() == 0 and all(shutil.which(name) for name in NEEDED)
pytestmark = [
    pytest.mark.linux,
    pytest.mark.skipif(not REAL, reason="needs root, sshd, ssh, ssh-keygen and tmux"),
]

TUI = r"""
import curses, os, sys
KEYS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keys.txt")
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
        with open(KEYS, "w") as written:  # every key the program took, for the test to compare in full
            written.write("".join(typed))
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

    def close(self) -> None:
        """`ssh` and the thread ended, also after a connection that failed (`_connect`)."""
        if self.thread is None:
            return
        if self.thread.is_alive():
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGKILL)
        self.thread.join(30)
        os.close(self.fd)


class Signer:
    def __init__(self, key: SigningKey, live: LiveHub) -> None:
        self.key, self.live = key, live

    def sign(self, method: str, path: str, body: bytes) -> Any:
        return SimpleNamespace(headers=signed_headers(self.key, self.live.clock, path, method))


class DeviceRequests(RequestService):
    """The device's request service with the one flow of a connection. `Flow`, `Incoming` and the service are the real
    classes, so what the terminal reads of its flow is what a device has, and its question whether the hub still serves
    a request (`Flow.confirm`, ADR-4880) goes to the real hub as the device. Stood in for: the daemon's context, the
    signed client of the hub, and the sealing and sending of an answer (it needs the device's database), whose
    answers to follow-ups are kept in `answers` as `(follow-up ID, body, final)`."""

    def __init__(self, desk: Desk, live: LiveHub, person: Actor, request_id: str, body: dict[str, Any]) -> None:
        host = SimpleNamespace(clock=time.monotonic, sleep=asyncio.sleep)
        client = SimpleNamespace(
            signer=Signer(_key(desk.scene.device, desk), live),
            origin=SimpleNamespace(ws_base_url=f"ws://127.0.0.1:{live.port}"),
            request=DeviceHub(desk.client(desk.scene.device)).request,  # `Flow.confirm` asks the real hub
        )
        sync: Any = SimpleNamespace(client=client)
        super().__init__(SimpleNamespace(log=io.StringIO(), host=host), sync, {})
        root = Incoming(request_id, person.id, device_end.KIND, "", 0.0, body, b"", person.id, person=True)
        self.flow = Flow(service=self, request=root, deadline=self.clock() + 600)
        self.answers: list[tuple[str, dict[str, object], bool]] = []
        self.event_loop: asyncio.AbstractEventLoop | None = None
        """The loop the connection runs in (`_connect`)."""

    async def respond(
        self, request: Incoming, body: Mapping[str, object], *, final: bool, outcome: str | None = None
    ) -> None:
        assert request is not self.flow.request  # `serve` answers only the follow-ups; the handler answers the root
        self.answers.append((request.id, dict(body), final))

    def hand_over(self, request: Incoming) -> None:
        """A follow-up for the flow, from another thread than the connection's (`RequestService.follow_up`)."""
        assert self.event_loop is not None
        self.event_loop.call_soon_threadsafe(self.flow.follow_ups.put_nowait, FollowUp(request))

    @property
    def over(self) -> bool:
        """The connection ended: nothing answers any more."""
        return self.event_loop is not None and self.event_loop.is_closed()


def _options(guest: Guest, **changes: Any) -> device_end.TerminalOptions:
    async def spawn(_context: Any, _vm: str, argv: Any) -> Any:
        return await asyncio.create_subprocess_exec(
            str(guest.wrapper),
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

    return device_end.TerminalOptions(pair_wait=20, connect=websocket_connect, spawn=spawn, **changes)


def _connect(
    desk: Desk,
    live: LiveHub,
    guest: Guest,
    *,
    person: Actor,
    driver: Any,
    directory: Path,
    opts: device_end.TerminalOptions | None = None,
    devices: list[DeviceRequests] | None = None,
) -> tuple[terminal.Joined, str, str]:
    """One connection: the request of `person`, the host key and the files of the tool, then the device end and the
    tool's bridge side by side, until both ended; `(the tool's end, the device's reason, request ID)`. The device's
    request service goes into `devices` when given (a test hands follow-ups to it). `driver.close` ends the person's
    `ssh` and every thread of the driver, also when the connection failed."""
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

    body = {"session": guest.session, "window": window, "public_key": public}
    requests = DeviceRequests(desk, live, person, request_id, body)
    if devices is not None:
        devices.append(requests)

    async def both() -> tuple[terminal.Joined, str]:
        requests.event_loop = asyncio.get_running_loop()
        served = device_end.serve(
            requests.flow, guest.session, "vm", public_key=public, key=key, opts=opts or _options(guest)
        )
        device = asyncio.ensure_future(served)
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
        await asyncio.wait({device}, timeout=5)  # the device ends with the connection
        if device.done():
            device.result()  # a device end that failed fails the test at once
        if driver.thread is not None:
            await asyncio.to_thread(driver.thread.join, 30)
        return joined, await asyncio.wait_for(device, 30)

    try:
        joined, reason = asyncio.run(both())
    finally:
        driver.close()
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
    assert attached.writer(guest.session) == writer.id  # the person the audit names for a typed turn (ADR-636)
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

    # the measured time from a key to its echo through the whole path: reported, judged by no test (ADR-3753)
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


PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 64


def _escaped(path: Path) -> str:
    """The path as macOS Terminal types a dropped file: every space escaped by a backslash."""
    return str(path).replace(" ", "\\ ")


@dataclass
class Dragger:
    """The person at the window (ADR-544 section "Files into the window"): the window's own pseudo terminal around
    `ssh` (`ptyrelay.Relay`) with the filter of the keys (`windowfiles.Filter`) in a terminal of 30 x 100; the person
    drags `shot` into it (macOS Terminal types the escaped path as a bracketed paste), then detaches."""

    shot: Path
    place: Callable[[list[str]], list[str]]
    screen: bytearray = field(default_factory=bytearray)
    said: list[str] = field(default_factory=list)
    thread: threading.Thread | None = None
    relay: ptyrelay.Relay | None = None
    far: int = -1
    near: int = -1
    stopped: threading.Event = field(default_factory=threading.Event)

    def start(self, argv: list[str]) -> None:
        self.far, self.near = pty.openpty()
        near = self.near
        fcntl.ioctl(near, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        keys = windowfiles.Filter(self.place)

        def popen(line: list[str], **streams: Any) -> Any:
            return subprocess.Popen(line, env={**os.environ, "TERM": "xterm-256color"}, **streams)

        self.relay = ptyrelay.Relay(argv, keys.feed, stdin=near, stdout=near, popen=popen)

        def say(line: str) -> None:
            self.said.append(line)
            assert self.relay is not None
            self.relay.say(line)

        keys.say = say
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _read(self, seconds: float, until: Callable[[], bool]) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not until() and not self.stopped.is_set():
            ready, _, _ = select.select([self.far], [], [], 0.02)
            if ready:
                try:
                    chunk = os.read(self.far, 65536)
                except OSError:
                    return
                self.screen += chunk

    def _run(self) -> None:
        self._read(8, lambda: "size=" in plain(self.screen))
        paste = windowfiles.PASTE_START + (_escaped(self.shot) + " ").encode() + windowfiles.PASTE_END
        os.write(self.far, paste)
        self._read(30, lambda: any(line.startswith("Put ") for line in self.said))
        self._read(1.5, lambda: False)  # the path reaches the program in the pane
        os.write(self.far, b"\x02d")
        self._read(10, lambda: "[detached" in plain(self.screen))

    def close(self) -> None:
        """`ssh`, the relay and every thread ended, also after a connection that failed (`_connect`); the window does
        the same in a `finally` (`agent_platform.terminal`)."""
        if self.relay is not None:
            try:
                self.relay.wait(5)
            except subprocess.TimeoutExpired:
                self.relay.process.kill()
                self.relay.wait()
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(30)
        for thread in self.relay.threads if self.relay is not None else ():
            thread.join(30)  # `Relay.close` waits only briefly for a file that is still on its way
        for fd in (self.far, self.near):
            if fd >= 0:
                os.close(fd)


class Browser:
    """The person's signed calls to the real hub, in the form the agent tool's `Account.call` has (so the tool's own
    upload, `agent_platform.attachments.send`, runs against the real hub's attachment routes)."""

    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    def call(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.actor.browser.request(method, path, json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()


class DeviceHub:
    """The device's signed client of the real hub in the form `AttachmentFetcher` and `RequestService.confirm` use
    (`await request(GET, path)`)."""

    def __init__(self, client: Any) -> None:
        self.client = client

    async def request(self, method: str, target: str) -> Any:
        answer = await asyncio.to_thread(self.client.request, method, target)
        assert answer.status_code == 200, answer.text
        return answer.json()


@dataclass
class Files:
    """The two ends of files into the window against the real hub. Real: the tool's upload
    (`agent_platform.attachments.send`), the hub's attachment and device-request routes, the device end's
    `files`/`_placed`, the runner's `AttachmentFetcher` (fetch, check, open), its tar (`attachments.archive`) and the
    guest's file import (`agent_guest.files.import_tar`). Stood in for: the session lookup and key load of
    `Deliverer.place_files` (its runner database; `tests/platform/runner/prompts/test_window_files.py`), the request
    service's hand-off of the follow-up to the flow of its root (`tests/platform/runner/requests`), and the reading
    of the device's answer (`windowfiles.Place` against the hub double, `tests/platform/tool/test_windowfiles.py`)."""

    desk: Desk
    guest: Guest
    devices: list[DeviceRequests] = field(default_factory=list)

    @property
    def workspace(self) -> Path:
        """The session's workspace on this machine (in the VM `/srv/sessions/<session>/work`)."""
        return self.guest.root / "session" / "work"

    def upload(self, path: str) -> dict[str, object]:
        """The window's upload of one file: sealed under the workgroup's key (the function `attachments.seal` calls),
        then the tool's own chunk upload and commit."""
        object_id = str(uuid7())
        ref, chunks = runner_attachment.seal_attachment(
            WK, object_id=object_id, name=os.path.basename(path), media_type="image/png", epoch=1,
            data=Path(path).read_bytes(), salt=os.urandom(32),
        )  # fmt: skip
        person: Any = Browser(self.desk.scene.writer)
        attachments.send(person, self.desk.scene.wg, [(ref, object_id, chunks)])
        return ref

    def window_place(self, paths: list[str]) -> list[str]:
        """The upload, the follow-up of the connection's own request, and the device's answer (the request service
        of a device hands the follow-up to the flow of its root)."""
        writer, device = self.desk.scene.writer, self.desk.scene.device
        (requests,) = self.devices
        root = requests.flow.id
        body = {"session": self.guest.session, "files": [self.upload(path) for path in paths]}
        envelope = self.desk.request(writer, device, "terminal.attach", follows=root, body=body)
        assert self.desk.send(writer, envelope).status_code == 200  # the hub takes it while the connection lasts
        request_id = str(envelope["header"]["id"])
        requests.hand_over(Incoming(request_id, writer.id, "terminal.attach", root, 0.0, body, b"", writer.id))
        end = time.monotonic() + 20
        while not requests.answers and not requests.over and time.monotonic() < end:
            time.sleep(0.05)
        ((_id, answer, final),) = requests.answers
        assert not final
        assert answer["step"] == "files", answer
        placed: Any = answer["paths"]
        return list(placed)

    async def device_place(self, _context: Any, session: str, directory: str, refs: Any) -> list[str]:
        """`Deliverer.place_files` without its database: fetched from the hub as the device, checked and opened with
        the workgroup's key, put into the session's workspace by the guest's import; their paths."""
        assert session == self.guest.session
        self.workspace.mkdir(parents=True, exist_ok=True)
        hub = DeviceHub(self.desk.client(self.desk.scene.device))
        files = await AttachmentFetcher(lambda: hub).files(refs, {1: WK})
        with await asyncio.to_thread(prompt_attachments.archive, files) as tar:
            where: Any = SimpleNamespace(workspace=str(self.workspace), uid=os.getuid())  # the guest's session
            await asyncio.to_thread(guest_files.import_tar, where, directory, tar, replace=True)
        names = [workspace_name(number, str(ref["name"])) for number, (ref, _data) in enumerate(files, 1)]
        return [str(self.workspace / directory / name) for name in names]


def test_a_dragged_png_reaches_the_pane_as_a_path_in_the_vm(
    hub: HubHarness, live: LiveHub, desk: Desk, guest: Guest, tmp_path: Path
) -> None:
    """A screenshot dragged into the window: the window uploads it as a sealed attachment of the task's workgroup (the
    hub's real routes), names it in a follow-up of its own `terminal.attach` request (the hub takes it while the
    connection lasts), the device fetches it from the hub, opens it and puts it into the session's workspace, and the
    program in the pane gets the path the file has in the VM - not the Mac path; the file there is byte-identical."""
    _task, session = desk.scene.start_session(desk.scene.device)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET id = %s WHERE id = %s", (guest.session, session))
    mac = tmp_path / "mac" / "TemporaryItems"
    mac.mkdir(parents=True)
    shot = mac / "Bildschirmfoto 2026-12-04 um 10.15.00.png"
    shot.write_bytes(PNG)
    files = Files(desk, guest)
    dragger = Dragger(shot, files.window_place)
    joined, reason, request_id = _connect(
        desk, live, guest, person=desk.scene.writer, driver=dragger, directory=tmp_path / "keys",
        opts=_options(guest, place=files.device_place), devices=files.devices,
    )  # fmt: skip
    (requests,) = files.devices
    assert dragger.relay is not None
    assert dragger.relay.wait(10) == 0  # detached
    assert (joined.access, reason) == ("write", "closed")
    vm_path = (
        files.workspace
        / f"attachments/window-{requests.answers[0][0]}"
        / ("1-Bildschirmfoto_2026-12-04_um_10.15.00.png")
    )
    assert vm_path.read_bytes() == PNG  # byte-identical in the session's workspace
    typed = (guest.root / "keys.txt").read_text(encoding="utf-8")
    assert typed == f"{vm_path} "  # the program in the pane got the VM path, not the Mac path
    assert str(shot) not in typed
    assert dragger.said[-1] == f"Put {shot.name} into the session."
    assert "files_placed count=1" in requests.context.log.getvalue()
    committed = desk.world.rows("SELECT count(*) FROM hub.attachment_object WHERE state = 'complete'")
    assert committed[0][0] == 1
    assert desk.state(request_id) in ("pending", "delivered")  # the follow-up's answer ended nothing at the hub


def test_a_connection_whose_device_end_fails_leaves_no_ssh_and_no_thread(
    hub: HubHarness, live: LiveHub, desk: Desk, guest: Guest, tmp_path: Path
) -> None:
    """The error of the device end reaches the test, and the person's end is cleaned up all the same: the window's
    `ssh`, its relay's threads and the thread of the person."""
    _task, session = desk.scene.start_session(desk.scene.device)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET id = %s WHERE id = %s", (guest.session, session))

    async def broken(_context: Any, _vm: str, _argv: Any) -> Any:
        raise RuntimeError("no sshd in this VM")

    files = Files(desk, guest)
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG)
    dragger = Dragger(shot, files.window_place)
    with pytest.raises(RuntimeError, match="no sshd in this VM"):
        _connect(
            desk, live, guest, person=desk.scene.writer, driver=dragger, directory=tmp_path / "keys",
            opts=replace(_options(guest), spawn=broken), devices=files.devices,
        )  # fmt: skip
    assert dragger.relay is not None
    assert dragger.thread is not None
    assert dragger.relay.process.poll() is not None
    assert not any(thread.is_alive() for thread in (dragger.thread, *dragger.relay.threads))


ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>78]")


def plain(screen: bytearray) -> str:
    """The text of what the terminal received, without its escape sequences (tmux moves the cursor over blanks)."""
    return ESCAPES.sub("", bytes(screen).decode("utf-8", "replace"))


def _touch(port: int) -> None:
    """A local connection that only opens and waits for the end (the bridge needs one before it asks the hub)."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as made:
        made.recv(1)
