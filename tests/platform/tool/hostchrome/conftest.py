"""Fixtures of the laptop bridge's tests (`agent_platform.hostchrome`, `test_hostchrome_*.py`): the bridge's home and
the owner's home, the fake protocol endpoint (`FakeChrome`), the owner's local service, and a real Chromium - headless,
with windows on a display or behind a forward proxy - whose `DevToolsActivePort` the bridge finds exactly as it finds
the owner's Chrome."""

from __future__ import annotations

import http.server
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_platform import hostchrome
from agent_platform.state import Home

from .support import BROWSER_PATH, HOST, NAMES, FakeChrome, ProxyHandler, Server6, ServiceHandler, start_chromium


@pytest.fixture
def home(tmp_path: Path) -> Home:
    found = Home(tmp_path / "home", "/nonexistent/security", keychain=False)
    found.ensure_dir()
    return found


@pytest.fixture
def user_home(tmp_path: Path) -> Path:
    found = tmp_path / "user"
    found.mkdir()
    return found


@pytest.fixture
def chrome(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeChrome]:
    """A fake Chrome whose port and path the bridge finds in `DevToolsActivePort`, as the owner's switch writes it."""
    found = FakeChrome()
    active = user_home / hostchrome.ACTIVE_PORT
    active.parent.mkdir(parents=True)
    active.write_text(f"{found.port}\n{BROWSER_PATH}\n")
    monkeypatch.setattr(hostchrome, "SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(hostchrome, "QUIET_SECONDS", 0.0)
    monkeypatch.setattr(hostchrome, "STILL_SECONDS", 0.0)
    monkeypatch.setattr(hostchrome, "END_SECONDS", 0.3)
    monkeypatch.setattr(hostchrome, "KEPT", {})
    monkeypatch.setattr(hostchrome, "SEEN", {})
    monkeypatch.setattr(hostchrome, "STEP", 0.0)
    monkeypatch.setattr(hostchrome, "resolve", lambda host: list(NAMES.get(host, [])), raising=False)
    yield found
    found.server.shutdown()


@pytest.fixture
def service() -> Iterator[tuple[int, int]]:
    """The owner's local service on `127.0.0.1` and on `::1` (its ports)."""
    ServiceHandler.hits.clear()
    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), ServiceHandler), Server6(("::1", 0), ServiceHandler)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield servers[0].server_address[1], servers[1].server_address[1]
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


@pytest.fixture
def real_chrome(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A headless Chromium with its own profile in the owner's place (`ACTIVE_PORT`), started with a debugging port of
    its own choice: it writes `DevToolsActivePort` there as Chrome does; the address of a local test page. Chromium and
    the bridge's resolver (`NAMES`) map the `.test` names: `bridge.test` (the test pages, `EXEMPT` on their port only),
    `probe.test` and `probe6.test` to this computer, and `rebind.test`, which the system resolves elsewhere and the
    browser to this computer."""
    with start_chromium(user_home, monkeypatch) as (port, _):
        yield f"http://{HOST}:{port}/start"


@pytest.fixture
def proxied_chrome(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """`real_chrome` behind a forward proxy on this computer (`--proxy-server`, `EXEMPT` on its port): the address of
    a test page on `public.test`, a name the system resolves to a public address only."""
    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    ProxyHandler.hosts.clear()
    try:
        with start_chromium(user_home, monkeypatch, proxy=proxy.server_address[1]) as (port, _):
            ProxyHandler.target = port
            yield f"http://public.test:{port}/start"
    finally:
        proxy.shutdown()
        proxy.server_close()


@pytest.fixture
def display() -> Iterator[str]:
    """A display server for a windowed Chromium (Review 1 pass 17 of #1044 at 8dea77d, defect P: a headless Chromium
    delivers input to a tab it does not show, a windowed one does not): a virtual X server (`Xvfb`) on a free display;
    the test is skipped where none can be started."""
    server = shutil.which("Xvfb")
    if server is None:
        pytest.skip("no display server can be started here: Xvfb is not installed (the windowed tests need one)")
    readable, writable = os.pipe()
    process = subprocess.Popen(  # Xvfb chooses a free display itself and names it on `-displayfd`
        [server, "-displayfd", str(writable), "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=(writable,),
    )
    os.close(writable)
    try:
        with os.fdopen(readable) as named:
            number = named.readline().strip()
        if not number.isdigit():
            pytest.skip("the display server Xvfb did not start here")
        yield f":{number}"
    finally:
        process.terminate()  # Xvfb removes its lock file itself
        process.wait()


@pytest.fixture
def windowed_chrome(user_home: Path, monkeypatch: pytest.MonkeyPatch, display: str) -> Iterator[str]:
    """`real_chrome` with windows on a display (not headless), as the owner's Chrome runs."""
    with start_chromium(user_home, monkeypatch, display=display) as (port, _):
        yield f"http://{HOST}:{port}/start"
