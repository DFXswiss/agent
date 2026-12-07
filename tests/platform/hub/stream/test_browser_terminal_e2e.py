"""E2E of the browser terminal (KONZEPT E-56 change of 2026-12-04, ADR-647): the whole path with real programs - a
real browser (Chromium, driven by Playwright) that runs the web client's own SSH client, tunnel records and xterm.js
screen (`web/e2e/terminal/`, built from `web/src`), the real hub app on uvicorn that serves that page under its own
headers and relays the terminal tunnel, the runner's device end (`agent_runner.terminal.requests.serve`), the guest
helper (`agent_guest.attach`: `hostkey`, one `sshd -i` per connection, the forced `tmux attach`), a real tmux server
and a curses program in its pane that stands in for Claude Code's TUI.

Shown: the screen arrives in the page, every key typed into the page arrives in the pane, the size of the page is the
size of the pane and follows a resize, a detach (`Ctrl-b d`) ends the connection and the program goes on, a second
connection attaches again, a reader sees the screen but its keys are not taken and its size does not count, and a
person without a right on the task gets no tunnel. The key of a connection is made in the page and cannot be read out
of it; the page talks to nobody but the hub it came from, under the hub's unchanged content security policy and
without an injected style; and what passes the hub is the pairing message and sealed records - neither the typed
text nor the screen's text is in any frame of the WebSocket.

The test stands in for the signed-in web app around the terminal (as `test_terminal_e2e.py` stands in for the agent
tool's account): it sends the person's sealed device request with the public key the page made and signs the
WebSocket upgrade with the person's session key; the web client's own code for those two steps
(`core/requests/client.ts`, `SignedClient.upgradeProtocols`) is covered by its unit tests and by the hub's test of
the signed subprotocol.

Needs what `test_terminal_e2e.py` needs (root, `sshd`, `ssh-keygen`, tmux on Linux) and the web client's toolchain
(`web/node_modules`, `npx`) with Playwright's Chromium; it is skipped elsewhere.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http.headers import CSP
from agent_hub.http.subprotocol import AUTH_PREFIX, SUBPROTOCOL
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.terminal import requests as device_end
from agent_runner.vnc.tunnel import new_key
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.stream import test_terminal_e2e as window
from tests.platform.hub.stream.support import LiveHub, free_port, live_hub, signed_headers
from tests.platform.hub.stream.test_terminal_e2e import REAL, Guest, _flow, _key, _options, _request

# the fixtures of the local window's end-to-end test: the scene's desk and the guest side with its tmux pane
desk = window.desk
guest = window.guest

WEB = Path(__file__).resolve().parents[4] / "web"
LIVE_PORT_OFFSET = 20
MARKER = "zq7marker"
VIOLATIONS = """document.addEventListener('securitypolicyviolation', (event) => {
  const root = document.documentElement;
  root.dataset.cspViolations = `${root.dataset.cspViolations ?? ''}${event.violatedDirective} `;
});"""
"""Installed before any script of the page: every refusal of the content security policy is counted."""
try:
    from playwright.sync_api import Browser, Page, sync_playwright

    PLAYWRIGHT = True
except ImportError:  # pragma: no cover - the test is skipped without it
    PLAYWRIGHT = False
BROWSER = REAL and PLAYWRIGHT and (WEB / "node_modules").is_dir() and shutil.which("npx") is not None
pytestmark = [
    pytest.mark.linux,
    pytest.mark.skipif(not BROWSER, reason="needs root, sshd, ssh-keygen, tmux, web/node_modules and Playwright"),
]


@pytest.fixture(scope="module")
def page_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The page of the test, built from the web client's sources."""
    out = tmp_path_factory.mktemp("terminal-page")
    built = subprocess.run(
        ["npx", "vite", "build", "--config", "e2e/terminal/vite.config.ts", "--outDir", str(out), "--logLevel", "warn"],
        cwd=WEB, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert built.returncode == 0, built.stdout + built.stderr
    return out


@pytest.fixture
def page_hub(hub: HubHarness, page_dir: Path) -> Iterator[LiveHub]:
    """The real hub on uvicorn with the test's page as its static directory."""
    config = dataclasses.replace(hub.config, static_dir=page_dir)
    with live_hub(hub, free_port(LIVE_PORT_OFFSET), config=config) as served:
        yield served


@pytest.fixture(scope="module")
def chromium() -> Iterator[Any]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


def wait(check: Callable[[], bool], seconds: float = 20.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


@dataclasses.dataclass
class Tab:
    """One page of the browser terminal and what it exchanged with the world."""

    page: Any
    frames: list[bytes | str] = dataclasses.field(default_factory=list)
    requests: list[str] = dataclasses.field(default_factory=list)
    console: list[str] = dataclasses.field(default_factory=list)
    sockets: list[str] = dataclasses.field(default_factory=list)

    def data(self, name: str) -> str:
        return str(self.page.evaluate("name => document.body.dataset[name] ?? ''", name))

    def rows(self) -> str:
        return self.data("rows")

    def size(self) -> tuple[int, int]:
        cols, rows = self.data("size").split("x")
        return int(cols), int(rows)


def open_tab(browser: Browser, live: LiveHub, width: int, height: int) -> Tab:
    page: Page = browser.new_context(viewport={"width": width, "height": height}).new_page()
    tab = Tab(page)

    def frame(payload: bytes | str) -> None:
        tab.frames.append(payload)

    def socket(opened: Any) -> None:
        tab.sockets.append(opened.url)
        opened.on("framesent", frame)
        opened.on("framereceived", frame)

    page.on("websocket", socket)
    page.on("request", lambda request: tab.requests.append(request.url))
    # errors of the page; the GPU driver's own performance notes of the headless browser are none
    page.on(
        "console",
        lambda message: (
            tab.console.append(message.text)
            if message.type == "error" and "GL Driver Message" not in message.text
            else None
        ),
    )
    page.on("pageerror", lambda error: tab.console.append(str(error)))
    page.add_init_script(VIOLATIONS)
    response = page.goto(f"http://127.0.0.1:{live.port}/")
    assert response is not None
    assert response.headers["content-security-policy"] == CSP  # the hub's own policy, unchanged
    page.wait_for_selector("body[data-ready='1']")
    return tab


def signed_protocols(person: Actor, live: LiveHub, path: str) -> list[str]:
    """The subprotocol offer of a browser's signed upgrade (`agent_hub.http.subprotocol`), signed by `person`."""
    headers = signed_headers(_key(person), live.clock, path)
    values = "\n".join(headers[name] for name in ("Agent-Key", "Agent-Time", "Agent-Nonce", "Agent-Signature"))
    return [SUBPROTOCOL, AUTH_PREFIX + base64.urlsafe_b64encode(values.encode("ascii")).decode("ascii").rstrip("=")]


@dataclasses.dataclass
class Connection:
    tab: Tab
    request_id: str
    device: threading.Thread
    reasons: list[str]

    def ended(self) -> str:
        """Why the device's end of the connection ended."""
        self.device.join(30)
        assert self.reasons, "the device end did not end"
        return self.reasons[0]


def connect(
    desk: Desk, live: LiveHub, guest: Guest, tab: Tab, *, person: Actor, signer: Actor | None = None, serve: bool = True
) -> Connection:
    """One connection of the page: the person's sealed request with the page's public key, the device end as the
    runner runs it, and the grant handed to the page with the upgrade `signer` (the person) signed."""
    public = tab.data("publicKey")
    request_id = _request(desk, person, guest.session, str(uuid7()), public)
    host = subprocess.run([str(guest.wrapper), "hostkey"], capture_output=True, text=True, check=True).stdout.strip()
    key = new_key()
    reasons: list[str] = []

    def device() -> None:
        flow = _flow(desk, live, request_id)
        served = device_end.serve(flow, guest.session, "vm", public_key=public, key=key, opts=_options(guest))
        reasons.append(asyncio.run(served))

    thread = threading.Thread(target=device, daemon=True)
    if serve:
        thread.start()
        time.sleep(0.3)
    path = f"/v1/sessions/{guest.session}/terminal/{request_id}"
    grant = {
        "session": guest.session,
        "requestId": request_id,
        "tunnelKey": b64u_encode(key),
        "hostKey": host,
        "protocols": signed_protocols(signer or person, live, path),
    }
    tab.page.evaluate("grant => document.dispatchEvent(new CustomEvent('terminal-grant', { detail: grant }))", grant)
    return Connection(tab, request_id, thread, reasons)


def wire(tab: Tab) -> bytes:
    """Everything that passed the page's WebSocket, as the hub saw it."""
    return b"\n".join(frame if isinstance(frame, bytes) else frame.encode("utf-8") for frame in tab.frames)


@dataclasses.dataclass
class Stage:
    """What every part of the test works with."""

    desk: Desk
    live: LiveHub
    guest: Guest
    browser: Any

    def tab(self, width: int, height: int) -> Tab:
        return open_tab(self.browser, self.live, width, height)

    def connect(self, tab: Tab, **who: Any) -> Connection:
        return connect(self.desk, self.live, self.guest, tab, **who)


def a_writer_works_in_the_pane(stage: Stage) -> tuple[Tab, Connection]:
    """The person who may write: the page's own key, the screen, keys, the size of the page, a resize, a detach."""
    guest = stage.guest
    first = stage.tab(1000, 600)
    assert first.data("publicKey").startswith("ssh-ed25519 ")
    assert (first.data("extractable"), first.data("exported")) == ("false", "no")  # the key cannot be read out
    joined = stage.connect(first, person=stage.desk.scene.writer)
    assert wait(lambda: first.data("step") == "attached"), (first.data("step"), first.data("reason"), first.console)
    assert first.data("access") == "write"
    assert wait(lambda: "TUI size=" in first.rows())  # the screen arrived and xterm.js drew it
    cols, rows = first.size()
    assert cols > 80
    assert rows > 20
    assert wait(lambda: guest.size() == f"{cols}x{rows - 1}")  # the page's size, one row for tmux's status line
    assert wait(lambda: f"TUI size={cols}x{rows - 1}" in first.rows())
    first.page.keyboard.type(f"hello {MARKER}")
    assert wait(lambda: f"typed:hello {MARKER}" in guest.pane())  # every key arrived in the pane
    assert wait(lambda: f"typed:hello {MARKER}" in first.rows())  # and the program's answer on the screen
    first.page.set_viewport_size({"width": 1300, "height": 800})
    assert wait(lambda: first.size() != (cols, rows))
    wide, tall = first.size()
    assert wide > cols
    assert tall > rows
    assert wait(lambda: guest.size() == f"{wide}x{tall - 1}")
    assert wait(lambda: f"TUI size={wide}x{tall - 1}" in first.rows())
    first.page.keyboard.press("Control+b")
    first.page.keyboard.press("d")
    assert wait(lambda: first.data("step") == "ended")
    assert first.data("reason") == "closed"
    assert joined.ended() == "closed"
    assert subprocess.run(["tmux", "-S", str(guest.socket), "has-session"], check=False).returncode == 0
    return first, joined


def the_hub_saw_ciphertext_only(stage: Stage, tab: Tab, joined: Connection) -> None:
    """The hub saw the pairing message and sealed records only - neither what was typed nor what the screen showed -,
    and the page talked to nobody but the hub it came from, under its policy, and injected no style."""
    session, port = stage.guest.session, stage.live.port
    seen = wire(tab)
    assert tab.sockets == [f"ws://127.0.0.1:{port}/v1/sessions/{session}/terminal/{joined.request_id}"]
    texts = [frame for frame in tab.frames if isinstance(frame, str)]
    assert texts == [f'{{"type":"paired","session":"{session}","access":"write"}}']
    assert len(tab.frames) > 20
    for secret in (MARKER, "hello", "TUI size", "typed:", "SSH-2.0", "tmux"):
        assert secret.encode() not in seen, secret
    origin = f"http://127.0.0.1:{port}/"
    assert tab.requests
    assert all(url.startswith(origin) for url in tab.requests), tab.requests
    assert not [url for url in tab.requests if "/v1/" in url and "/terminal/" not in url]
    assert tab.console == []
    assert tab.page.evaluate("document.documentElement.dataset.cspViolations ?? ''") == ""
    assert tab.page.locator("style").count() == 0
    assert int(tab.data("canvases")) > 0


def a_reader_watches_beside_a_writer(stage: Stage) -> None:
    """A second page attaches to the same program; a reader beside it sees the screen, but no key is taken and its
    size does not count (tmux lets a read-only client's size count only while it is the only client)."""
    guest, scene = stage.guest, stage.desk.scene
    again = stage.tab(1000, 600)
    rejoined = stage.connect(again, person=scene.writer)
    assert wait(lambda: again.data("step") == "attached")
    assert wait(lambda: f"typed:hello {MARKER}" in again.rows())  # the program went on meanwhile
    again.page.keyboard.type("again")
    assert wait(lambda: "again" in guest.pane())
    before = guest.pane()
    size = guest.size()
    watcher = stage.tab(700, 400)
    watching = stage.connect(watcher, person=scene.reader)
    assert wait(lambda: watcher.data("step") == "attached")
    assert watcher.data("access") == "read"
    assert wait(lambda: "TUI size=" in watcher.rows())
    assert watcher.size() != again.size()
    watcher.page.keyboard.type("nope")
    time.sleep(1.0)
    assert guest.pane() == before
    assert guest.size() == size
    texts = [frame for frame in watcher.frames if isinstance(frame, str)]
    assert texts == [f'{{"type":"paired","session":"{guest.session}","access":"read"}}']
    watcher.page.close()  # closing the page ends the connection
    assert watching.ended() == "closed"
    again.page.close()
    assert rejoined.ended() == "closed"


def test_the_browser_terminal_is_a_real_tmux_attach_over_ssh(
    hub: HubHarness, page_hub: LiveHub, desk: Desk, guest: Guest, chromium: Any
) -> None:
    stage = Stage(desk, page_hub, guest, chromium)
    _task, session = desk.scene.start_session(desk.scene.device)
    with hub.pool.connection() as connection, connection.transaction():
        # the session of the scene is the guest's pane: the same ID
        connection.execute("UPDATE hub.session SET id = %s WHERE id = %s", (guest.session, session))

    first, joined = a_writer_works_in_the_pane(stage)
    the_hub_saw_ciphertext_only(stage, first, joined)
    a_reader_watches_beside_a_writer(stage)

    # a person without a right on the task gets no tunnel for somebody else's request; nothing starts in the VM
    outsider = stage.tab(700, 400)
    stage.connect(outsider, person=desk.scene.writer, signer=desk.scene.stranger, serve=False)
    assert wait(lambda: outsider.data("step") == "ended")
    assert outsider.data("reason") == "not_joined"  # refused before the upgrade is accepted
    assert outsider.data("rows").strip() == ""
    assert not any(guest.run.iterdir())  # every connection's directory is gone, none was made
