"""U-RUN-login (ADR-538 section 2, ADR-106 section 2): the image of the login containers (`agent_runner/login/image`).

Its browser runs with a window on the container's own virtual display, as the login VM's browser does: a headless
Chromium names itself `HeadlessChrome`, and the provider showed its check for humans again after every answer of the
owner (2026-12-24, the central executor's host). The options and the display start of `server.js` run with Node; the
browser itself runs with the Playwright of the web client where Xvfb is installed, as in the image. Without Node,
Playwright or Xvfb those tests are skipped, unless `LOGIN_IMAGE_TEST_REQUIRED=1` says the machine must run them."""

from __future__ import annotations

import asyncio
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

from agent_platform.vnc import vnc_response
from agent_platform.vnctrace import Stream, Trace
from agent_runner.login import container, pages
from agent_runner.login.sandbox import Picture, ProcessSandbox

REPO_ROOT = Path(__file__).resolve().parents[4]
IMAGE_DIR = REPO_ROOT / "src" / "agent_runner" / "login" / "image"
SERVER = IMAGE_DIR / "server.js"
NODE_MODULES = REPO_ROOT / "web" / "node_modules"
REQUIRED_ENV = "LOGIN_IMAGE_TEST_REQUIRED"
TOKEN = "0123456789abcdef0123456789abcdef"
WORKER = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))
"""The xdist worker: the heavy run gives the tests of this file to several at once, and each needs a display and a port
of its own."""
TEST_DISPLAY = f":{98 - WORKER}"
LONG_PAGE = (
    "<!doctype html><html><body style='margin:0'><div style='height:3000px;width:100%'>"
    "<input type='email' name='email'><button type='submit'>Continue with email</button></div></body></html>"
)
"""A sign-in page that scrolls: a browser with a window draws its scrollbar."""


def _unavailable(reason: str) -> NoReturn:
    if os.environ.get(REQUIRED_ENV) == "1":
        pytest.fail(f"{REQUIRED_ENV}=1 but {reason}")
    pytest.skip(reason)


def node(script: str, env: dict[str, str] | None = None, timeout: float = 60) -> str:
    """The standard output of `script` run by Node with `server.js` as `server` (its `main` does not run)."""
    program = shutil.which("node")
    if program is None:
        _unavailable("Node is not installed")
    prelude = f"const server = require({json.dumps(str(SERVER))});\n"
    done = subprocess.run(
        [program, "-e", prelude + script],
        env=env if env is not None else dict(os.environ),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_image_installs_its_display_and_says_so() -> None:
    """The image installs Xvfb and carries the label the runner requires of an image whose browser has a window."""
    text = (IMAGE_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "socat tini x11vnc xvfb" in text
    assert f'LABEL {container.LABEL_VNC}="{container.VNC_SERVER}"' in text
    assert f"COPY --chmod=0555 vnc.sh {container.VNC_HELPER}" in text
    assert f'LABEL {container.LABEL_SCREEN}="{container.SCREEN_WINDOW}"' in text
    assert f'LABEL {container.LABEL_PLAYWRIGHT}="${{PLAYWRIGHT_VERSION}}"' in text


def test_the_browser_server_runs_with_a_window_of_the_viewport_on_its_display() -> None:
    found = json.loads(
        node(
            "process.stdout.write(JSON.stringify(server.launchOptions("
            f"{json.dumps(TOKEN)}, ':99', {{LOGIN_TOKEN: 'x', PATH: '/usr/bin'}})))"
        )
    )
    assert found["headless"] is False
    assert found["env"] == {"PATH": "/usr/bin", "DISPLAY": ":99"}  # the token is never the browser's
    assert found["args"] == ["--window-position=0,0", "--window-size=1280,800"]
    assert (found["host"], found["port"], found["wsPath"]) == ("127.0.0.1", 3000, f"/{TOKEN}")
    assert found["proxy"] == {"server": container.PROXY_IN_CONTAINER}
    sizes = json.loads(
        node("process.stdout.write(JSON.stringify([server.VIEWPORT, server.SCREEN, server.DISPLAY_NAME]))")
    )
    assert sizes == [container.VIEWPORT, {"width": 1360, "height": 1024}, ":99"]


def test_without_its_display_the_server_has_none_and_never_a_headless_browser(tmp_path: Path) -> None:
    """No Xvfb, or one that ends before it draws: `startDisplay` answers null (the server then ends, the login goes on
    as after any sandbox that could not start); an Xvfb whose socket appears is the display."""
    ends = tmp_path / "ends"
    ends.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    ends.chmod(0o755)
    draws = tmp_path / "draws"
    sockets = tmp_path / "sockets"
    sockets.mkdir()
    draws.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/argv\ntouch {sockets}/X99\nexec sleep 30\n', encoding="utf-8")
    draws.chmod(0o755)
    where = json.dumps(str(sockets))
    script = (
        "(async () => {"
        f" const missing = await server.startDisplay({json.dumps(str(tmp_path / 'none'))}, {where});"
        f" const ended = await server.startDisplay({json.dumps(str(ends))}, {where}, 3000);"
        f" const shown = await server.startDisplay({json.dumps(str(draws))}, {where}, 3000);"
        " process.stdout.write(JSON.stringify([missing, ended, shown !== null]));"
        " if (shown) shown.kill();"
        "})()"
    )
    assert json.loads(node(script)) == [None, None, True]
    argv = (tmp_path / "argv").read_text(encoding="utf-8").split()
    assert argv == [":99", "-screen", "0", "1360x1024x24", "-nolisten", "tcp"]


@pytest.fixture(scope="module")
def display() -> Iterator[str]:
    """A real Xvfb on `TEST_DISPLAY` with the image's screen, beside any display of the image's own number."""
    if not Path("/usr/bin/Xvfb").is_file():
        _unavailable("Xvfb is not installed (apt-get install xvfb)")
    started = subprocess.Popen(
        ["/usr/bin/Xvfb", TEST_DISPLAY, "-screen", "0", "1360x1024x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        listens = Path(f"/tmp/.X11-unix/X{TEST_DISPLAY[1:]}")
        for _ in range(50):
            if listens.exists():
                break
            time.sleep(0.1)
        yield TEST_DISPLAY
    finally:
        started.terminate()
        started.wait(10)


VNC_PORT = 5998 - WORKER
FAKE_SERVER = """#!/usr/bin/env python3
import socket, sys, time
args = sys.argv[1:]
secret = args[args.index("-passwdfile") + 1].removeprefix("rm:")
open({seen!r}, "w").write(" ".join(args) + chr(10) + open(secret).read())
server = socket.create_server(("127.0.0.1", int(args[args.index("-rfbport") + 1])))
time.sleep(60)
"""


def helper(tmp_path: Path, command: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess[str]:
    """`vnc.sh` with a directory, a port and a display of the test (its server named by `env`)."""
    if not Path("/proc/net/tcp").is_file():
        _unavailable("the helper reads /proc/net/tcp (Linux, as in the image)")
    own = {"LOGIN_VNC_DIR": str(tmp_path / "vnc"), "LOGIN_VNC_PORT": str(VNC_PORT), "LOGIN_VNC_DISPLAY": TEST_DISPLAY}
    return subprocess.run(
        ["/bin/sh", str(IMAGE_DIR / "vnc.sh"), command],
        input=stdin,
        env={**os.environ, **own, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_helper_starts_the_server_for_one_password_and_stops_it(tmp_path: Path) -> None:
    seen = tmp_path / "seen"
    server = tmp_path / "server"
    server.write_text(FAKE_SERVER.format(seen=str(seen)), encoding="utf-8")
    server.chmod(0o755)
    env = {"LOGIN_VNC_SERVER": str(server)}
    for wrong in ("", "short\n", "Ab3dEf7h9\n", "Ab3dEf7!\n"):
        refused = helper(tmp_path, "start", wrong, **env)
        assert (refused.returncode, refused.stdout) == (1, '{"ok":false}\n')
    assert not seen.exists()
    pids = []
    try:
        for password in ("Ab3dEf7h", "Zy9xWv8u"):  # the second start replaces the first server
            started = helper(tmp_path, "start", password + "\n", **env)
            assert (started.returncode, started.stdout) == (0, '{"ok":true}\n')
            argv, given = seen.read_text(encoding="utf-8").splitlines()
            assert given == password
            assert password not in argv
            assert "-localhost" in argv.split()
            assert f"-display {TEST_DISPLAY}" in argv
            assert "-seldir recv" in argv
            assert (tmp_path / "vnc").stat().st_mode & 0o077 == 0
            pids.append(int((tmp_path / "vnc" / "server.pid").read_text(encoding="utf-8")))
        assert not running(pids[0])
        assert running(pids[1])
    finally:
        stopped = helper(tmp_path, "stop", **env)
    assert stopped.returncode == 0
    assert not running(pids[1])
    assert list((tmp_path / "vnc").iterdir()) == []  # neither the password nor the process ID stays
    assert helper(tmp_path, "stop", **env).returncode == 0
    ends = helper(tmp_path, "start", "Ab3dEf7h\n", LOGIN_VNC_SERVER="/bin/false")
    assert (ends.returncode, ends.stdout) == (1, '{"ok":false}\n')
    assert helper(tmp_path, "other").returncode == 2


def test_the_helper_kills_a_server_that_ignores_its_end(tmp_path: Path) -> None:
    server = tmp_path / "server"
    ignores = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nargs ="
    source = FAKE_SERVER.format(seen=str(tmp_path / "seen")).replace("args =", ignores, 1)
    server.write_text(source, encoding="utf-8")
    server.chmod(0o755)
    env = {"LOGIN_VNC_SERVER": str(server)}
    started = helper(tmp_path, "start", "Ab3dEf7h\n", **env)
    assert (started.returncode, started.stdout) == (0, '{"ok":true}\n')
    pid = int((tmp_path / "vnc" / "server.pid").read_text(encoding="utf-8"))
    try:
        os.kill(pid, signal.SIGTERM)
        time.sleep(0.3)
        assert running(pid)  # its end alone is not enough
        assert helper(tmp_path, "stop", **env).returncode == 0
        assert not running(pid)
        assert list((tmp_path / "vnc").iterdir()) == []
    finally:
        if running(pid):
            os.kill(pid, signal.SIGKILL)


def running(pid: int) -> bool:
    """Whether the process lives (an ended one nobody waited for yet does not)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_the_real_server_of_the_image_answers_a_viewer_on_the_display(tmp_path: Path, display: str) -> None:
    """x11vnc on a real Xvfb through the helper, where the image's packages are installed: a viewer gets the RFB
    greeting and is asked for the password (security type 2)."""
    for program in ("x11vnc", "socat"):
        if not Path(f"/usr/bin/{program}").is_file():
            _unavailable(f"{program} is not installed (apt-get install x11vnc socat)")
    started = helper(tmp_path, "start", "Ab3dEf7h\n")
    try:
        assert started.stdout == '{"ok":true}\n', started.stderr
        assert not (tmp_path / "vnc" / "passwd").exists()  # read and removed by the server
        env = {**os.environ, "LOGIN_VNC_PORT": str(VNC_PORT)}
        viewer = subprocess.Popen(
            ["/bin/sh", str(IMAGE_DIR / "vnc.sh"), "connect"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
        )
        try:
            assert viewer.stdin is not None
            assert viewer.stdout is not None
            assert viewer.stdout.read(12) == b"RFB 003.008\n"
            viewer.stdin.write(b"RFB 003.008\n")
            viewer.stdin.flush()
            offered = viewer.stdout.read(1)[0]
            assert viewer.stdout.read(offered) == b"\x02"
        finally:
            viewer.kill()
            viewer.wait(10)
    finally:
        helper(tmp_path, "stop")


def test_the_real_server_sends_a_viewer_of_a_still_picture_no_clipboard(tmp_path: Path, display: str) -> None:
    """ADR-106 section 4c: x11vnc sent an empty clipboard 15 to 17 s after its first viewer, when nothing on the screen
    changed; macOS Screen Sharing left at that moment. A viewer that looks for 19 s gets pictures only."""
    if not Path("/usr/bin/x11vnc").is_file():
        _unavailable("x11vnc is not installed (apt-get install x11vnc)")
    got: list[str] = []
    started = helper(tmp_path, "start", "Ab3dEf7h\n")
    try:
        assert started.stdout == '{"ok":true}\n', started.stderr
        with socket.create_connection(("127.0.0.1", VNC_PORT), timeout=10) as viewer, viewer.makefile("rb") as server:
            assert server.read(12) == b"RFB 003.008\n"
            viewer.sendall(b"RFB 003.008\n")
            assert server.read(2) == b"\x01\x02"
            viewer.sendall(b"\x02")
            viewer.sendall(vnc_response("Ab3dEf7h", server.read(16)))
            assert server.read(4) == bytes(4)
            viewer.sendall(b"\x01")
            viewer.sendall(struct.pack(">BxHi", 2, 1, 0) + struct.pack(">BBHHHH", 3, 0, 0, 0, 1360, 1024))
            viewer.sendall(struct.pack(">BBHHHH", 3, 1, 0, 0, 1360, 1024))  # then only what changes
            trace = Trace(os.open(os.devnull, os.O_WRONLY))
            stream = Stream(lambda began, name, size: got.append(name), trace._screen)
            until = time.monotonic() + 19
            while (left := until - time.monotonic()) > 0:
                if select.select([viewer], [], [], left)[0]:
                    chunk = viewer.recv(65536)
                    assert chunk, "the server closed the connection"
                    stream.passed(chunk, 0.0)
            os.close(trace.descriptor)
    finally:
        helper(tmp_path, "stop")
    assert got[:2] == ["ServerInit", "FramebufferUpdate"]
    assert set(got[2:]) <= {"FramebufferUpdate"}


def test_on_the_display_the_browser_is_no_headless_one_and_has_a_window(display: str) -> None:
    """The browser `server.js` launches, on a real Xvfb: its user agent does not name `HeadlessChrome` (2026-12-24: the
    image's headless browser did), it draws a window with its bars, and its page has the viewport the pictures are
    scaled to. Runs where Xvfb is installed, as in the image."""
    if shutil.which("node") is None:
        _unavailable("Node is not installed")
    if not (NODE_MODULES / "playwright" / "package.json").is_file():
        _unavailable("web/node_modules has no Playwright (npm ci in web/)")
    env = dict(os.environ, NODE_PATH=str(NODE_MODULES))
    script = (
        "const { chromium } = require('playwright');"
        "(async () => {"
        # the server's own options on the test's display and a free port: the test runs beside other displays
        f" const own = server.launchOptions({json.dumps(TOKEN)}, {json.dumps(display)}, process.env);"
        " const options = { ...own, port: 0 };"
        " delete options.proxy;"
        " const launched = await chromium.launchServer(options);"
        " const browser = await chromium.connect(launched.wsEndpoint());"
        f" const context = await browser.newContext({{ viewport: {json.dumps(container.VIEWPORT)} }});"
        " const page = await context.newPage();"
        " const seen = await page.evaluate(() => [navigator.userAgent, outerWidth, outerHeight, innerWidth,"
        "   innerHeight]);"
        " process.stdout.write(JSON.stringify(seen));"
        " await browser.close(); await launched.close();"
        "})().catch((e) => { console.error(e); process.exit(1); });"
    )
    agent, outer_w, outer_h, inner_w, inner_h = json.loads(node(script, env, timeout=120))
    assert "HeadlessChrome" not in agent
    assert "Chrome/" in agent
    assert (inner_w, inner_h) == (1280, 800)
    assert outer_h > inner_h  # a real window with its bars
    assert outer_w <= 1360  # on its screen
    assert outer_h <= 1024


def jpeg_size(data: bytes) -> tuple[int, int]:
    """Width and height of a JPEG from its frame header."""
    at = 2
    while at < len(data):
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2 : at + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return width, height
        at += 2 + length
    raise AssertionError("no frame header")


def test_in_a_window_the_picture_is_the_area_a_click_is_scaled_to(display: str) -> None:
    """Review 1 of 6bdf85f2: with a window the browser draws a scrollbar on a page that scrolls; the picture is the
    visual viewport `CLASSIFY` names as `view`, never the viewport with the scrollbar, so the owner's click lands where
    it was given."""
    playwright = pytest.importorskip("playwright.async_api")

    async def main() -> tuple[pages.Page, Picture | None]:
        manager = playwright.async_playwright()
        driver = await manager.__aenter__()
        try:
            browser = await driver.chromium.launch(headless=False, env={**os.environ, "DISPLAY": display})
            context = await browser.new_context(viewport=container.VIEWPORT)
            page = await context.new_page()
            await page.set_content(LONG_PAGE)
            box = ProcessSandbox(manager, context, page, 10.0)
            seen = pages.parse(json.dumps(await page.evaluate(pages.CLASSIFY)))
            return seen, await box.picture()
        finally:
            await manager.__aexit__(None, None, None)

    try:
        seen, picture = asyncio.run(main())
    except Exception as error:  # no Chromium of the login extra here
        if "Executable doesn't exist" in str(error):
            _unavailable("the Chromium of the login extra is not installed (python -m playwright install chromium)")
        raise
    assert picture is not None
    assert seen.width < 1280  # the window's scrollbar takes its part of the viewport
    assert (picture.width, picture.height) == (seen.width, seen.height)
    assert jpeg_size(picture.jpeg) == (picture.width, picture.height)
