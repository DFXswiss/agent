"""U-RUN-browser helper: the platform browser helper `workvm-browser` of the work image
(docs/platform/spec/13-work-vm.md section 13.3, ADR-085 section 5; decision KOR-44 point 5 pins the snapshot format
here).

The helper runs with Node and the Playwright of the web client (`web/node_modules`, the browsers of
`PLAYWRIGHT_BROWSERS_PATH`) against a local HTTP server on 127.0.0.1: state directory and socket come from the test
overrides `WORKVM_BROWSER_DIR` and `WORKVM_BROWSER_SOCKET`, `WORKVM_BROWSER_START=direct` starts the daemon without
systemd. Without Node or Playwright the browser tests are skipped, unless `WORKVM_BROWSER_TEST_REQUIRED=1` says the
machine must run them (then they fail). The static checks of the image wiring always run."""

from __future__ import annotations

import base64
import contextlib
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_platform.operate import Secret, seal_secret

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "images" / "workvm" / "files" / "usr" / "local" / "bin" / "workvm-browser"
PROVISION = REPO_ROOT / "images" / "workvm" / "provision.sh"
NODE_MODULES = REPO_ROOT / "web" / "node_modules"
REQUIRED_ENV = "WORKVM_BROWSER_TEST_REQUIRED"
CHROMIUM_PROBE = "process.exit(require('fs').existsSync(require('playwright').chromium.executablePath()) ? 0 : 3)"
ANSWER_KEYS = {
    "ok",
    "error",
    "notice",
    "url",
    "title",
    "tab",
    "tabs",
    "snapshot",
    "masked",
    "result",
    "file",
    "human_check",
}
"""The answer is text: no picture of the page (ADR-085 amendment of 2026-12-12); `Helper.call` checks the exact keys."""
DOWNLOAD = b"report bytes \x00\x01\x02 end\n"
PAGES: dict[str, tuple[str, bytes]] = {
    "/": (
        "text/html",
        b"""<!doctype html><html><head><title>Start</title></head><body>
<h1>Welcome</h1>
<p>Plain text block <b>with bold</b> part.</p>
<a href="/signin">Sign in</a>
<a href="/report.bin">Report</a>
<a href="/second" target="_blank">Open second</a>
<label for="color">Color</label>
<select id="color"><option value="r">Red</option><option value="g">Green</option></select>
<button onclick="alert('hello there')">Alert me</button>
<iframe src="/frame" title="Inner"></iframe>
<div style="height:3000px"></div><p id="bottom">Bottom line</p>
</body></html>""",
    ),
    "/frame": ("text/html", b"<!doctype html><body><button>Frame button</button></body>"),
    "/signin": (
        "text/html",
        b"""<!doctype html><html><head><title>Sign in</title></head><body>
<form action="/welcome" method="get">
<label for="user">User</label><input id="user" name="user">
<label for="pw">Password</label><input id="pw" name="pw" type="password">
<button type="submit">Continue</button>
</form></body></html>""",
    ),
    "/second": ("text/html", b"<!doctype html><title>Second</title><p>Second page</p>"),
    "/report.bin": ("application/octet-stream", DOWNLOAD),
    "/signup": (
        "text/html",
        b"""<!doctype html><html><head><title>Sign up</title></head><body>
<form action="/welcome" method="get">
<label for="user">User</label><input id="user" name="user">
<label for="pw">Password</label><input id="pw" name="pw" type="password">
<label for="again">Repeat</label><input id="again" type="password">
<button type="submit">Join</button>
</form>
<button onclick="document.getElementById('said').textContent =
  pw.value === again.value ? 'same ' + pw.value.length : 'different'">Compare</button>
<button onclick="pw.type = 'text'">Reveal</button>
<button onclick="document.getElementById('said').textContent = 'It is ' + pw.value">Tell</button>
<button onclick="alert('x'.repeat(292) + pw.value)">Alert</button>
<label id="empty"><b>Empty</b></label>
<label>Note<textarea id="note"></textarea></label>
<div contenteditable="true"><p id="inner">edit</p></div>
<p id="said">nothing</p>
</body></html>""",
    ),
    "/shows": (
        "text/html",
        b"""<!doctype html><html><head><title>Shows</title></head><body>
<input id="pw" type="password"><div id="host"></div><div id="out"></div>
<button id="open">open</button><button id="closed">closed</button><button id="field">field</button>
<button id="upper">upper</button><button id="parts">parts</button><button id="frame">frame</button>
<button id="option">option</button><button id="hint">hint</button>
<script>
const shadow = (mode) => (v) => { host.attachShadow({ mode }).innerHTML = `<p>Signed in as ${v}</p>`; };
const shows = {
  open: shadow('open'),
  closed: shadow('closed'),
  field: (v) => { host.attachShadow({ mode: 'closed' }).innerHTML = `<input value="${v}">`; },
  upper: (v) => { out.innerHTML = `<p style="text-transform: uppercase">${v}</p>`; },
  parts: (v) => { out.innerHTML = Array.from(v, (c) => `<span>${c}</span>`).join(' '); },
  frame: (v) => { out.innerHTML = `<iframe srcdoc="<p>${v}</p>"></iframe>`; },
  option: (v) => { out.innerHTML = `<select><option>${v}</option></select>`; },
  hint: (v) => { out.innerHTML = `<input placeholder="${v}">`; },
};
for (const name of Object.keys(shows)) {
  document.getElementById(name).addEventListener('click', () => shows[name](document.getElementById('pw').value));
}
</script></body></html>""",
    ),
    "/fields": (
        "text/html",
        b"""<!doctype html><html><head><title>Fields</title></head><body>
<label>Short<input id="short" maxlength="8"></label>
<label>Code<input id="code"></label>
<div id="edit" contenteditable="true" aria-label="Edit"></div>
<button id="cut">cut</button><button id="squeeze">squeeze</button>
<button id="former">former</button><button id="capitals">capitals</button><button id="tell">tell</button>
<button id="turn">turn</button><button id="plain">plain</button><button id="group">group</button>
<button id="first">first</button><button id="discard">discard</button>
<button id="echo">echo</button>
<input id="mail" type="email" aria-label="Mail"><button id="written">written</button>
<button id="label" aria-labelledby="edit">label</button>
<p id="said"></p><div id="links"></div>
<script>
const said = document.getElementById('said'), code = document.getElementById('code');
const edit = document.getElementById('edit');
document.getElementById('cut').onclick = () => {
  for (const type of ['input', 'change']) code.addEventListener(type, () => { code.value = code.value.slice(0, 5); });
};
document.getElementById('squeeze').onclick = () => {
  code.addEventListener('input', () => { code.value = [...code.value].slice(0, 9).reverse().join(''); });
};
document.getElementById('written').onclick = () => {
  said.textContent = 'It is ' + document.getElementById('mail').value;
};
document.getElementById('group').onclick = () => {
  code.addEventListener('input', () => { code.value = code.value && code.value.slice(0, 2) + '-'; });
};
document.getElementById('discard').onclick = () => { code.addEventListener('input', () => { code.value = ''; }); };
document.getElementById('echo').onclick = () => {
  code.addEventListener('input', () => { if (code.value) said.textContent = 'It was ' + code.value; });
};
document.getElementById('first').onclick = () => {
  code.addEventListener('input', () => { code.value = code.value.replace(/^-/, ''); });
};
code.addEventListener('keydown', (event) => { if (event.key === 'Enter') said.textContent = 'Sent'; });
document.getElementById('former').onclick = () => { document.getElementById('short').value = 'former'; };
document.getElementById('capitals').onclick = () => {
  code.addEventListener('input', () => { code.value = code.value.toUpperCase().replaceAll(' ', ''); });
};
document.getElementById('tell').onclick = () => { said.textContent = 'It is ' + code.value; };
document.getElementById('turn').onclick = () => {
  code.value = [...code.value].reverse().join('');
  code.style.removeProperty('-webkit-text-security');
  edit.textContent = [...edit.textContent].reverse().join('');
};
document.getElementById('plain').onclick = () => { code.type = 'button'; edit.removeAttribute('contenteditable'); };
code.addEventListener('input', () => {
  const link = document.createElement('a');
  link.href = '/named'; link.download = code.value + '.txt'; link.textContent = 'Save';
  document.getElementById('links').replaceChildren(link);
});
</script></body></html>""",
    ),
    "/named": ("application/octet-stream", DOWNLOAD),
    "/outer": (
        "text/html",
        b'<!doctype html><title>Outer</title><iframe src="/checked" width="400"></iframe>',
    ),
    "/hidden": (
        "text/html",
        b'<!doctype html><title>Outer</title><iframe src="/checked" style="display:none"></iframe>',
    ),
    "/many": (
        "text/html",
        b"<!doctype html><title>Outer</title>"
        + b'<iframe src="/frame" style="display:none"></iframe>' * 40
        + b'<iframe src="/checked" width="400"></iframe>',
    ),
    "/full": (  # as many shown frames as are looked at, the check in the last one
        "text/html",
        b"<!doctype html><title>Outer</title>"
        + b'<iframe src="/frame" width="40" height="40"></iframe>' * 31
        + b'<iframe src="/checked" width="400"></iframe>',
    ),
    "/crowded": (
        "text/html",
        b"<!doctype html><title>Outer</title>"
        + b'<iframe src="/frame" width="40" height="40"></iframe>' * 50
        + b'<iframe src="/checked" width="400"></iframe>',
    ),
    "/moment": ("text/html", b"<!doctype html><title>Just a moment...</title><p>Checking</p>"),
    "/checked": (
        "text/html",
        b"""<!doctype html><title>Form</title><form><div class="g-recaptcha" style="width:300px;height:80px">
<textarea name="g-recaptcha-response" style="display:none"></textarea></div></form>
<button onclick="document.querySelector('textarea').value = 'passed'">Pass</button>""",
    ),
}


class Handler(http.server.BaseHTTPRequestHandler):
    # Chromium opens connections ahead that carry no request; without a read timeout their thread waits for the browser
    # to close them and outlives the test (`threadcheck`, HOT-15)
    timeout = 2

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/welcome":
            user = self.path.split("user=", 1)[1].split("&", 1)[0] if "user=" in self.path else ""
            body = f"<!doctype html><title>Welcome</title><p>Signed in as {user}</p>".encode()
            content_type = "text/html"
        elif path in PAGES:
            content_type, body = PAGES[path]
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if path == "/report.bin":
            self.send_header("Content-Disposition", 'attachment; filename="report.bin"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def test_the_image_installs_the_helper_and_runs_its_selftest() -> None:
    text = PROVISION.read_text(encoding="utf-8")
    assert 'install -m 0755 "$FILES/usr/local/bin/workvm-browser" /usr/local/bin/workvm-browser' in text
    assert 'install -m 0755 "$FILES/usr/local/bin/workvm-browse" /usr/local/bin/workvm-browse' in text
    assert "/usr/local/bin/workvm-browser selftest" in text
    assert text.index("workvm-browser selftest") < text.index('touch "$GUARD"')
    assert "rm -rf /var/lib/workvm-browser" in text


def test_the_helper_keeps_the_production_defaults() -> None:
    source = HELPER.read_text(encoding="utf-8")
    assert source.startswith("#!/usr/bin/env node\n")
    assert os.access(HELPER, os.X_OK)
    assert "process.env.WORKVM_BROWSER_DIR || '/var/lib/workvm-browser'" in source
    assert "process.env.WORKVM_BROWSER_SOCKET || '/run/workvm-browser.sock'" in source
    assert "`--unit=${UNIT}`, '--collect'" in source
    assert "const UNIT = 'workvm-browser';" in source
    assert "const CALL_MS = 25000;" in source
    # ADR-106: with Xvfb Chromium draws into the display :99 (a person can take it over by VNC), else headless
    assert "headless: screen === null" in source
    assert "const DISPLAY_NAME = ':99';" in source
    assert "const XVFB = '/usr/bin/Xvfb';" in source
    assert "process.env.WORKVM_BROWSER_DISPLAY === 'none'" in source
    assert "'--no-sandbox'" in source
    assert "acceptDownloads: true" in source


def _unavailable(reason: str) -> None:
    if os.environ.get(REQUIRED_ENV) == "1":
        pytest.fail(f"{REQUIRED_ENV}=1 but {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def node_env() -> dict[str, str]:
    node = shutil.which("node")
    if node is None:
        _unavailable("Node is not installed")
    if not (NODE_MODULES / "playwright" / "package.json").is_file():
        _unavailable("web/node_modules has no Playwright (npm ci in web/)")
    env = dict(os.environ, NODE_PATH=str(NODE_MODULES))
    probe = subprocess.run(
        [
            str(node),
            "-e",
            "const fs=require('fs');process.exit(fs.existsSync(require('playwright').chromium.executablePath())?0:3)",
        ],
        env=env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if probe.returncode != 0:
        _unavailable("the Chromium of Playwright is not installed (npx playwright install chromium)")
    return env


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class Helper:
    def __init__(self, env: dict[str, str], state: Path, socket: Path) -> None:
        self.state = state
        self.socket = socket
        self.env = dict(
            env,
            WORKVM_BROWSER_DIR=str(state),
            WORKVM_BROWSER_SOCKET=str(socket),
            WORKVM_BROWSER_START="direct",
            WORKVM_BROWSER_LOOPBACK="1",  # the site of these tests is http on 127.0.0.1
        )

    def run(self, *args: str, stdin: bytes = b"", timeout: float = 60) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["node", str(HELPER), *args], input=stdin, env=self.env, capture_output=True, timeout=timeout, check=False
        )

    def call(self, tool: str, *, picture: bool = False, **arguments: Any) -> dict[str, Any]:
        request: dict[str, Any] = {"tool": tool, "arguments": arguments, **({"picture": True} if picture else {})}
        result = self.run("call", stdin=json.dumps(request).encode())
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        lines = result.stdout.decode().splitlines()
        assert len(lines) == 1
        answer: dict[str, Any] = json.loads(lines[0])
        assert set(answer) == (ANSWER_KEYS | {"image"} if picture else ANSWER_KEYS)
        return answer

    def restart(self) -> None:
        """The daemon ends, and the next call starts another one in the same state directory."""
        pid = int((self.state / "serve.pid").read_text(encoding="utf-8"))
        self.stop()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        raise AssertionError("the daemon still runs")

    def stop(self) -> None:
        pid_file = self.state / "serve.pid"
        if pid_file.is_file():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGTERM)


@pytest.fixture(scope="module")
def helper(node_env: dict[str, str]) -> Iterator[Helper]:
    yield from a_browser(node_env)


@pytest.fixture
def fresh(node_env: dict[str, str]) -> Iterator[Helper]:
    """A browser of its own: one that took a vault secret runs no expression any more, and the other way round."""
    yield from a_browser(node_env)


def a_browser(node_env: dict[str, str]) -> Iterator[Helper]:
    # A short socket path: macOS limits Unix socket paths to 104 bytes.
    base = Path(tempfile.mkdtemp(prefix="wb-", dir="/tmp"))
    instance = Helper(node_env, base / "state", base / "b.sock")
    try:
        yield instance
    finally:
        instance.stop()
        shutil.rmtree(base, ignore_errors=True)


def ref(snapshot: str, role: str, name: str) -> str:
    match = re.search(rf'^\s*- {role} "{re.escape(name)}" \[ref=((?:f[0-9]+)?e[0-9]+)\]', snapshot, re.MULTILINE)
    assert match is not None, snapshot
    return match.group(1)


def test_the_helper_takes_a_picture_only_when_a_request_asks_for_it() -> None:
    source = HELPER.read_text(encoding="utf-8")
    assert "request && request.picture === true" in source
    assert source.index("if (wantPicture) {") < source.index("answer.image = await within(this.image(page)")


def test_selftest_starts_the_daemon_with_a_private_socket(helper: Helper) -> None:
    result = helper.run("selftest")
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b'{"ok":true}\n'
    assert helper.socket.stat().st_mode & 0o777 == 0o600


def test_navigate_answers_the_page_with_snapshot_refs_and_no_picture(helper: Helper, site: str) -> None:
    answer = helper.call("browser_navigate", url=f"{site}/")
    assert (answer["ok"], answer["error"], answer["masked"], answer["result"], answer["file"]) == (
        True,
        None,
        False,
        None,
        None,
    )
    assert (answer["url"], answer["title"]) == (f"{site}/", "Start")
    assert answer["tab"] == 0
    assert answer["tabs"][answer["tab"]]["active"] is True
    snapshot = answer["snapshot"]
    assert '- heading "Welcome" [level=1]' in snapshot
    assert '- text "Plain text block with bold part."' in snapshot
    assert re.search(r'- link "Sign in" \[ref=e[0-9]+\] href=' + re.escape(f"{site}/signin"), snapshot)
    assert re.search(r'- combobox "Color" \[ref=e[0-9]+\] value="Red"', snapshot)
    assert '  - option "Green"' in snapshot
    assert re.search(r'- iframe "Inner" \[frame=f1\]\n  - button "Frame button" \[ref=f1e1\]', snapshot)
    assert "image" not in answer
    without = helper.call("browser_scroll", dy=300, snapshot=False)
    assert (without["ok"], without["snapshot"]) == (True, "")
    # only a request that asks for it - the login sandbox's check for humans - gets the viewport JPEG
    pictured = helper.call("browser_evaluate", picture=True, expression="0", snapshot=False)
    image = pictured["image"]
    assert set(image) == {"width", "height", "jpeg"}
    data = base64.b64decode(image["jpeg"], validate=True)
    assert data[:2] == b"\xff\xd8"
    assert len(data) <= 100 * 1024
    assert 0 < image["width"] <= 960


def test_the_screen_holds_the_whole_window() -> None:
    """The X screen of the window is taller than the viewport: the browser's bars fit on it, so a person on VNC sees and
    reaches the whole page (with a screen of the viewport's size the window reached 131 pixels below its edge)."""
    source = HELPER.read_text(encoding="utf-8")
    assert "const SCREEN = { width: 1360, height: 1024 };" in source
    assert "const screenSize = `${SCREEN.width}x${SCREEN.height}x24`;" in source
    # no flag disguises the browser (ADR-100 section 4, ADR-106 section 2)
    assert "AutomationControlled" not in source


def test_on_the_display_the_window_fits_its_screen_and_the_page_its_viewport(
    node_env: dict[str, str], site: str
) -> None:
    """2026-12-23 (Review 2): the window the browser gets on the X display, not only the helper's source: it is no
    larger than its screen (a person on VNC reaches the whole page), the page keeps the viewport the pictures are scaled
    to. Runs where Xvfb is installed, as in the image."""
    if not Path("/usr/bin/Xvfb").is_file():
        _unavailable("Xvfb is not installed (apt-get install xvfb)")
    base = Path(tempfile.mkdtemp(prefix="wd-", dir="/tmp"))
    shown = Helper(node_env, base / "state", base / "d.sock")
    shown.env.pop("WORKVM_BROWSER_DISPLAY", None)
    try:
        shown.call("browser_navigate", url=f"{site}/")
        found = shown.call(
            "browser_evaluate",
            snapshot=False,
            expression="[outerWidth, outerHeight, innerWidth, innerHeight]",
        )
        outer_w, outer_h, inner_w, inner_h = json.loads(found["result"])
        # the page's `screen` is the emulated viewport: the X screen is the one the helper's Xvfb was started with
        listed = subprocess.run(["pgrep", "-a", "Xvfb"], capture_output=True, text=True, check=False).stdout
        sizes = re.findall(r":99 -screen 0 ([0-9]+)x([0-9]+)x24", listed)
        assert sizes, listed
        screen_w, screen_h = (int(value) for value in sizes[0])
        assert (screen_w, screen_h) == (1360, 1024)
        assert outer_w <= screen_w
        assert outer_h <= screen_h
        assert outer_h > inner_h  # a real window with its bars, on the display
        assert (inner_w, inner_h) == (1280, 800)
    finally:
        shown.stop()
        shutil.rmtree(base, ignore_errors=True)


def test_select_and_click_in_a_frame_by_ref(helper: Helper, site: str) -> None:
    page = helper.call("browser_navigate", url=f"{site}/")
    chosen = helper.call("browser_select", target=ref(page["snapshot"], "combobox", "Color"), values=["Green"])
    assert chosen["ok"] is True
    assert re.search(r'- combobox "Color" \[ref=e[0-9]+\] value="Green"', chosen["snapshot"])
    clicked = helper.call("browser_click", target=ref(chosen["snapshot"], "button", "Frame button"))
    assert clicked["ok"] is True, clicked["error"]


def test_sign_in_masks_the_password_and_submits(helper: Helper, site: str) -> None:
    start = helper.call("browser_navigate", url=f"{site}/")
    signin = helper.call("browser_click", target=ref(start["snapshot"], "link", "Sign in"))
    assert (signin["ok"], signin["title"]) == (True, "Sign in")
    user = helper.call("browser_type", target=ref(signin["snapshot"], "textbox", "User"), text="alice")
    assert (user["ok"], user["masked"]) == (True, False)
    assert re.search(r'- textbox "User" \[ref=e[0-9]+\] value="alice"', user["snapshot"])
    password = helper.call("browser_type", target=ref(user["snapshot"], "textbox", "Password"), text="s3cret")
    assert (password["ok"], password["masked"]) == (True, True)
    assert re.search(r'- textbox "Password" \[ref=e[0-9]+\] type=password value="••••"', password["snapshot"])
    assert "s3cret" not in json.dumps(password)
    submitted = helper.call(
        "browser_type", target=ref(password["snapshot"], "textbox", "User"), text="bob", submit=True
    )
    assert (submitted["ok"], submitted["masked"], submitted["title"]) == (True, False, "Welcome")
    assert "Signed in as bob" in submitted["snapshot"]


def test_a_dialog_is_accepted_and_reported(helper: Helper, site: str) -> None:
    page = helper.call("browser_navigate", url=f"{site}/")
    answer = helper.call("browser_click", target=ref(page["snapshot"], "button", "Alert me"))
    assert answer["ok"] is True
    assert answer["notice"] == 'The alert dialog "hello there" was accepted.'
    assert helper.call("browser_dialog", action="dismiss")["ok"] is True
    dismissed = helper.call("browser_click", target="text=Alert me")
    assert dismissed["notice"] == 'The alert dialog "hello there" was dismissed.'
    assert helper.call("browser_dialog", action="accept")["ok"] is True


def test_evaluate_hover_wait_and_press(helper: Helper, site: str) -> None:
    helper.call("browser_navigate", url=f"{site}/")
    evaluated = helper.call("browser_evaluate", expression="document.title + ':' + location.pathname")
    assert (evaluated["ok"], evaluated["result"]) == (True, '"Start:/"')
    assert helper.call("browser_hover", target="h1")["ok"] is True
    waited = helper.call("browser_wait", text="Bottom line", url="127.0.0.1", ms=10, timeout_ms=2000)
    assert waited["ok"] is True
    assert helper.call("browser_press", key="End")["ok"] is True
    assert helper.call("browser_scroll", target="#bottom")["ok"] is True


def test_tabs_new_select_close_and_popup(helper: Helper, site: str) -> None:
    page = helper.call("browser_navigate", url=f"{site}/")
    popup = helper.call("browser_click", target=ref(page["snapshot"], "link", "Open second"))
    assert popup["ok"] is True
    assert "A new tab opened" in popup["notice"]
    assert popup["title"] == "Second"
    count = len(popup["tabs"])
    opened = helper.call("browser_tabs", action="new", url=f"{site}/signin")
    assert (len(opened["tabs"]), opened["tab"], opened["title"]) == (count + 1, count, "Sign in")
    selected = helper.call("browser_tabs", action="select", index=0)
    assert (selected["tab"], selected["tabs"][0]["active"]) == (0, True)
    closed = helper.call("browser_tabs", action="close", index=count)
    assert len(closed["tabs"]) == count
    helper.call("browser_tabs", action="close", index=count - 1)
    listed = helper.call("browser_tabs", action="list")
    assert listed["ok"] is True
    missing = helper.call("browser_tabs", action="select", index=40)
    assert (missing["ok"], missing["error"]) == (False, "There is no tab 40.")


def test_download_by_target_and_by_url(helper: Helper, site: str) -> None:
    page = helper.call("browser_navigate", url=f"{site}/")
    by_target = helper.call("browser_download", target=ref(page["snapshot"], "link", "Report"))
    assert by_target["ok"] is True, by_target["error"]
    file = by_target["file"]
    assert (file["name"], file["bytes"]) == ("report.bin", len(DOWNLOAD))
    assert Path(file["path"]).read_bytes() == DOWNLOAD
    assert Path(file["path"]).parent.parent == helper.state / "downloads"
    by_url = helper.call("browser_download", url=f"{site}/report.bin")
    assert by_url["ok"] is True, by_url["error"]
    assert Path(by_url["file"]["path"]).read_bytes() == DOWNLOAD
    assert by_url["file"]["path"] != file["path"]


def test_screenshot_writes_a_png(helper: Helper, site: str) -> None:
    helper.call("browser_navigate", url=f"{site}/")
    answer = helper.call("browser_screenshot", full_page=True)
    file = answer["file"]
    assert answer["ok"] is True
    data = Path(file["path"]).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert (file["bytes"], Path(file["path"]).parent) == (len(data), helper.state / "screenshots")


def test_upload_sets_the_files_of_an_input(helper: Helper, site: str, tmp_path: Path) -> None:
    upload = tmp_path / "note.txt"
    upload.write_text("hello", encoding="utf-8")
    helper.call("browser_navigate", url=f"{site}/")
    helper.call(
        "browser_evaluate",
        expression="(() => { const i = document.createElement('input'); i.type = 'file'; i.id = 'up';"
        " document.body.prepend(i); return true; })()",
    )
    answer = helper.call("browser_upload", target="#up", files=[str(upload)])
    assert answer["ok"] is True, answer["error"]
    assert 'type=file value="note.txt"' in answer["snapshot"]


def test_a_failed_action_is_ok_false_with_the_current_page(helper: Helper, site: str) -> None:
    helper.call("browser_navigate", url=f"{site}/")
    stale = helper.call("browser_click", target="e999")
    assert stale["ok"] is False
    assert stale["error"].startswith("Unknown ref e999")
    assert (stale["title"], stale["url"]) == ("Start", f"{site}/")
    assert "Welcome" in stale["snapshot"]
    assert "image" not in stale
    missing = helper.call("browser_click", target="#nothing-here", snapshot=False)
    assert missing["ok"] is False
    assert len(missing["error"]) <= 2048
    unknown = helper.call("browser_fly")
    assert (unknown["ok"], unknown["error"]) == (False, 'Unknown tool "browser_fly".')
    broken = helper.run("call", stdin=b"not json")
    assert json.loads(broken.stdout)["ok"] is False
    thrown = helper.call("browser_evaluate", expression="(() => { throw new Error('boom') })()")
    assert thrown["ok"] is False
    assert "boom" in thrown["error"]


def test_stream_prints_header_lines_and_jpeg_frames(helper: Helper, site: str) -> None:
    helper.call("browser_navigate", url=f"{site}/")
    process = subprocess.Popen(
        ["node", str(HELPER), "stream", "5", "60", "640"],
        env=helper.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        assert process.stdin is not None
        header = json.loads(process.stdout.readline())
        assert set(header) == {"bytes", "width", "height"}
        frame = process.stdout.read(header["bytes"])
        assert frame[:2] == b"\xff\xd8"
        assert len(frame) == header["bytes"]
        assert 0 < header["width"] <= 640
        assert 0 < header["height"] <= 400
        # a page at rest still shows: a picture again after the keyframe time without any paint
        second = json.loads(process.stdout.readline())
        assert process.stdout.read(second["bytes"])[:2] == b"\xff\xd8"
        assert 0 < second["width"] <= 640
        process.stdin.close()
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert helper.run("stream", "0", "60", "640").returncode == 2


CANARY = 'Pw"1 <&+\u00fc/CANARY-42'
"""A value whose forms in HTML, JSON, a URL and base64 all differ."""


def sealed(helper: Helper, url: str, value: str = CANARY) -> str:
    """The value as the person's tool seals it, with the tool's own code: one implementation against the other."""
    return seal_secret(helper.call("browser_key", snapshot=False)["result"], Secret(url, value))


def unseen(answer: dict[str, Any]) -> bool:
    return "CANARY" not in json.dumps(answer) and "Pw" not in json.dumps(answer)


def test_a_vault_secret_is_typed_twice_and_never_answered(fresh: Helper, site: str) -> None:
    """ADR-5285: password and confirmation from one sealed value; no answer holds it, whatever the page does."""
    page = fresh.call("browser_navigate", url=f"{site}/signup")
    for name in ("Password", "Repeat"):
        typed = fresh.call("browser_type", target=ref(page["snapshot"], "textbox", name), secret=sealed(fresh, site))
        assert (typed["ok"], typed["masked"]) == (True, True), typed["error"]
        assert unseen(typed)
        page = fresh.call("browser_snapshot")
    compared = fresh.call("browser_click", target="text=Compare")
    assert f"same {len(CANARY)}" in compared["snapshot"]
    refused = fresh.call("browser_evaluate", expression="document.getElementById('pw').value")
    assert refused["ok"] is False
    assert "A secret of the vault was typed in this browser" in refused["error"]
    # the page shows the field as text: the answer masks it and the picture shows dots
    revealed = fresh.call("browser_click", target="text=Reveal")
    assert re.search(r'textbox "Password" \[ref=e[0-9]+\] value="\u2022{4}"', revealed["snapshot"])
    assert unseen(revealed)
    assert fresh.call("browser_screenshot")["ok"] is True
    # the page writes it into its text: masked there, and no picture is taken
    told = fresh.call("browser_click", target="text=Tell")
    assert "It is \u2022\u2022\u2022\u2022" in told["snapshot"]
    assert unseen(told)
    shot = fresh.call("browser_screenshot")
    assert (shot["ok"], shot["file"]) == (False, None)
    assert "no screenshot is taken" in shot["error"]
    # the form carries it in its address
    sent = fresh.call("browser_click", target="text=Join")
    assert (sent["ok"], sent["title"]) == (True, "Welcome")
    assert "pw=\u2022\u2022\u2022\u2022" in sent["url"]
    assert unseen(sent)


def test_a_vault_secret_goes_only_to_its_own_site_and_browser(fresh: Helper, site: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/signup")
    other = fresh.call("browser_type", target="#pw", secret=sealed(fresh, "https://shop.example"))
    assert other["ok"] is False
    assert other["error"] == f"The field belongs to {site}, not to the vault item's https://shop.example."
    for broken in ("AAAA", sealed(fresh, "http://shop.example"), sealed(fresh, site)[:-4] + "AAAA"):
        refused = fresh.call("browser_type", target="#pw", secret=broken)
        assert refused["ok"] is False
        assert refused["error"].startswith("The secret was not sealed for this browser")
    sent = fresh.call("browser_type", target="#pw", secret=sealed(fresh, site), submit=True)
    assert (sent["ok"], sent["title"]) == (True, "Welcome"), sent["error"]
    assert unseen(sent)


def test_a_vault_secret_typed_through_a_label_is_guarded_in_its_field(fresh: Helper, site: str) -> None:
    """A label stands for its field."""
    backwards = "[...document.querySelectorAll('input, textarea')].map((el) => [...el.value].reverse().join(''))"
    for target in ("text=Password", "text=Note", "#inner", "#note"):
        fresh.call("browser_navigate", url=f"{site}/signup")
        typed = fresh.call("browser_type", target=target, secret=sealed(fresh, f"{site}/login?x=1"))
        assert (typed["ok"], typed["masked"]) == (True, True), typed["error"]
        assert unseen(typed)
        assert fresh.call("browser_evaluate", expression=backwards)["ok"] is False
    fresh.call("browser_navigate", url=f"{site}/signup")
    for target in ("text=Empty", "#said", "text=Compare"):
        refused = fresh.call("browser_type", target=target, secret=sealed(fresh, site))
        assert refused["ok"] is False
        assert "no field a vault secret can be typed into" in refused["error"]
    fresh.call("browser_type", target="text=Password", secret=sealed(fresh, site))
    told = fresh.call("browser_click", target="text=Alert")  # the limit of a notice cuts the value
    assert "was accepted" in told["notice"]
    assert unseen(told)


def test_a_covered_field_stands_as_a_mask_whatever_the_page_makes_of_it(fresh: Helper, site: str) -> None:
    """ADR-5285: the field is covered by where it is, not by what it holds."""
    value = "Canary-Value-42"
    parts = ("Canary", "Value", "yranaC", "eulaV", "24-")
    fresh.call("browser_navigate", url=f"{site}/fields")
    for target in ("#code", "#edit"):
        typed = fresh.call("browser_type", target=target, secret=sealed(fresh, site, value))
        assert typed["ok"] is True, typed["error"]
    for button in ("#turn", "#plain"):
        told = fresh.call("browser_click", target=button)
        assert told["ok"] is True, told["error"]
        assert not [part for part in parts if part in json.dumps(told)], button
        assert len(re.findall(r'- textbox "[^"]*" \[ref=e[0-9]+\] value="\u2022{4}"', told["snapshot"])) == 2


@pytest.mark.parametrize(
    ("value", "written"), [("ada", "ADA"), ("canary 42 value", "CANARY42VALUE"), ("stra\u00dfe", "STRASSE")]
)
def test_a_field_that_writes_the_whole_vault_secret_in_another_way_keeps_it_covered(
    fresh: Helper, site: str, value: str, written: str
) -> None:
    fresh.call("browser_navigate", url=f"{site}/fields")
    fresh.call("browser_click", target="#capitals")
    typed = fresh.call("browser_type", target="#code", secret=sealed(fresh, site, value))
    assert typed["ok"] is True, typed["error"]
    assert re.search(r'- textbox "Code" \[ref=e[0-9]+\] value="\u2022{4}"', typed["snapshot"])
    told = fresh.call("browser_click", target="#tell")
    assert "It is \u2022\u2022\u2022\u2022" in told["snapshot"]  # the field holds it
    assert written not in json.dumps([typed, told], ensure_ascii=False)


def test_a_part_of_a_secret_is_told_from_another_writing_of_it(node_env: dict[str, str]) -> None:
    script = """
const { holdsAll } = require(process.argv[1]);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([held, value]) => holdsAll(held, value))));
"""
    cases = [
        ("ADA", "ada", True),
        ("0791234567", "079 123 45 67", True),
        ("\u00c9a", "e\u0301a", True),
        ("42-eulaV", "Value-42", True),
        ("AD", "ada", False),
        ("ad", "ada", False),
        ("Value42", "Value-42", False),
        ("VALUE", "Canary-Value-42", False),
        ("12-", "123", False),
        ("123-456", "1234567", False),
        ("12-3", "123!", False),
        ("1234-567-", "12345678", False),
        ("123-456-7", "1234567", True),
        ("02.01.2027", "2027-01-02", True),
        ("+41 79 123 45 67", "079 123 45 67", True),
        ("+41 79 123 45 6", "079 123 45 67", False),
        ("+", "0", False),
        ("zoe", "zo\u00eb", True),
        ("\u2022" * 8, "Value-42", True),
        ("\u2022" * 7, "Value-42", False),
        ("\u2022\u2022\u2022\u2022\u2022 42", "Value-42", True),
        ("\u2022\u2022\u2022\u20225678", "12345678", True),
        ("\u2022\u20225678", "12345678", False),
        ("\u2022\u2022-", "123", False),
        ("\u2022" * 8, "pass word", False),
        ("\u2022" * 9, "pass word", True),
        ("\u2022" * 4 + " " + "\u2022" * 4, "pass word", True),
        ("\u2022" * 4, "pass ", False),
        ("\u2022" * 19, "correct horse battery", False),
        ("\u2022\u2022/\u2022\u2022", "12-34", True),
        ("\u2022" * 9, "Stra\u00dfe-42", True),
        ("\u2022" * 8, "Stra\u00dfe-42", False),
        ("\u2022" * 6, "\u0439\u043e\u0434123", True),
        ("\u2022" * 5, "\u0439\u043e\u0434123", False),
        ("\u2022" * 3, "\u304c12", True),
        ("\u2022" * 2, "\u304c12", False),
        ("\u2022" * 4, "\ud55c\uae0012", True),
        ("\u2022" * 3, "\ud55c\uae0012", False),
        ("\u2022" * 2, "\u00bda", True),
        ("\u2022" * 2, "\U0001f600\U0001f600", False),
        ("079 123 45 67", "(079)1234567", True),
        ("079 123 45 6", "(079)1234567", False),
        ("+41 79 123 45 67", "+41(0)791234567", True),
        ("00123", "000123", False),
        ("41791234567", "+41(79)1234567", False),
        ("+41 79 123 45 67", "+41(79)1234567", True),
        ("A/B-", "A-B-", True),
        ("-A/B", "-A-B", True),
        ("A/B", "A-B-", False),
        ("\u2022ss", "\u00dfss", True),
        ("s\u2022", "\u00dfs", True),
        ("ss", "\u00dfss", False),
        ("+4179123456", "+4179(0)123456", False),
        ("+4179123456", "+417(0)9123456", False),
        ("0041 79 123 456", "+4179(0)123456", False),
        ("+4179 0 123456", "+4179(0)123456", True),
        ("+423 123 45 67", "+423(0)1234567", True),
        ("+1 555 123 45 67", "+1(0)5551234567", True),
        ("0791234567", "(079) 123-45-67", False),
        ("12345", "+1(23)45", False),
        ("0012345", "00123-45", False),
        ("STRA\u1e9eE", "stra\u00dfe", True),
        ("\u2022\u2022\u2022\u2022\u2022/56", "12-34-56", True),
        ("\u2022\u2022\u2022\u2022/56", "12-34-56", False),
        ("\u2022\u2022\u2022\u2022\u202256", "12-34-56", False),
        ("\u2022\u2022/\u2022\u2022 \u2022\u2022", "12-34-56", True),
        ("Lukasz", "\u0141ukasz", True),
        ("Geheim42", "Geheim42\u00b4", False),
        ("Geheim42", "Geheim42\u00a8", False),
        ("\u0915", "\u0915\u093f", False),
        ("it's - so", "it\u2019s \u2013 so", True),
        ("12 345", "12345-", False),
        ("12345X", "12345-", False),
        ("Value 42", "Value-42", True),
        ("2027 01 02", "2027-01-02", True),
        ("079123 45", "079-123 45", False),
        ("a-b", "-a-b", False),
        ("a-b", "a-b-", False),
        ("a-b", "-a/b", False),
        ("-a b", "-a-b", True),
        ("a-b c", "-a-b-c", False),
        ("1-2/3", "1-2-3", True),
        ("\u2022-\u2022", "-a-b", False),
        ("Geheim42\u00b4", "Geheim 42\u00b4", True),
        ("Geheim42\u00a8", "Geheim 42 \u00a8", True),
        ("Geheim42", "Geheim 42 \u00b4", False),
        ("+41 79 123 45 6", "079 123 45 61", False),
        ("0041 79 123 45 6", "079 123 45 61", False),
        ("+41 79 123 45 67", "(079) 123 45 67", True),
        ("0041 79 123 45 67", "+41 79 123 45 67", True),
        ("+41 (0)79 123 45 67", "+41 79 123 45 67", True),
        ("+4112", "1234", False),
        ("+12.00", "12", True),
        ("+1 234.00", "1234", True),
        ("+4321", "1234", True),
        ("+21", " 12 ", True),
        ("+1 234 567.00", "1234567", True),
        ("+12345", "23451", True),
        ("+41\u201379\u20131234567", "079 123 45 67", True),
        ("+41\u201379\u2013123456", "079 123 45 61", False),
        ("+41 79 123 45 6", "79 123 45 61", False),
        ("+41 79 13 45 67", "79 123 45 67 4", False),
        ("00/12", "12/00", True),
        ("004321", "123400", True),
        ("00-05-01", "1.5.00", True),
        ("00-05-0", "1.5.00", False),
        ("0041123", "12345", False),
        ("0041 79 123 45", "079 123 45 1", False),
        ("+1555123", "5551231", False),
        ("(+41) 79 123 45 67", "079 123 45 67", True),
        ("(+41) 79 123 45 6", "079 123 45 67", False),
        ("+7 912 345-67-89", "8 912 345-67-89", False),
        ("079 123 45 67", "079-1234567\n", True),
        ("02. 01. 2027", "2027-01-02\n", True),
        ("02. 01. 202", "2027-01-02\n", False),
        ("hans@xn--mller-kva.ch", "hans@m\u00fcller.ch", True),
        ("hans@xn--mller-kva.c", "hans@m\u00fcller.ch", False),
        ("p@ss", "p@ss/w\u00f6rd", False),
        ("abc@xn--r8jz45g.xn--zckzah", "abc@\u4f8b\u3048\u3002\u30c6\u30b9\u30c8", True),
        ("abc@xn--r8jz45g.xn--zckza", "abc@\u4f8b\u3048\u3002\u30c6\u30b9\u30c8", False),
        ("a@xn--mller-kva.ch,b@xn--mller-kva.ch", "a@m\u00fcller.ch, b@m\u00fcller.ch", True),
        ("0041 079 123 45 67", "0041791234567", True),
        ("0041 079 123 45 67", "+41791234567", True),
        ("+41 079 123 45 67", "0041791234567", True),
        ("0041 079 123 45 6", "0041791234567", False),
        ("0041 079 123 45 6", "0041791234560", False),
        ("0041 079 123 45 6", "+41791234560", False),
        ("+39 6 1234 5678", "+390612345678", False),
        ("+41 079 123 45 6", "079 123 45 61", False),
        ("+41 (079) 123 45 6", "079 123 45 61", False),
        ("0041 079 123 45 6", "079 123 45 64", False),
        ("+41 079 123 45 61", "079 123 45 61", True),
        ("+41 (0)79 123 45 6", "+41 79 123 45 60", False),
        ("1,234,567", "1'234'567", True),
        ("1 234 567", "1\u2019234\u2019567", True),
        ("1 234567", "1'234'567", False),
        ("1,234,56", "1'234'567", False),
        ("+41 (79) 123 45 67", "(+41) (0)791234567", True),
        ("+41 (79) 123 45 6", "(+41) (0)79123456 7", False),
        ("0041 79 123 45 67", "(0041)(0)791234567", False),  # shorter, and the brackets are gone
        ("(0041) 79 123 45 67", "(0041)(0)791234567", True),
        ("+41 79 123 45 67 ", "+41-(0)79-1234567", True),
        ("+41 79 123 45 67", "\uff10\uff17\uff19 1234567", True),
        ("+41 41 123 45 67", "041 123 45 67", True),
        ("0041 41 123 45 67", "041 123 45 67", True),
        ("+41 041 123 45 67", "041 123 45 67", True),
        ("+39 041 123 4567", "041 1234567", True),
        ("+41 123 45 67", "041 123 45 67", False),
        ("0041 123 45 67", "041 123 45 67", False),
        ("+41 41 123 45 6", "041 123 45 67", False),
        ("+41 123", "041 123", False),
        ("0041 123", "041 123", False),
        ("0041 001 23 45", "041 001 23 45", False),
        ("(0041) 123", "041 123", False),
        ("0041 41 123", "041 123", True),
        ("00200", "0200", True),  # filled up with a zero
        ("0020 50", "05 0200", True),
        ("007/0", "0/700", True),
        ("0041.50", "041.50", True),
        ("0041.500000", "041.500000", True),
        ("00123456789", "0123456789", True),
        ("00123 456 789", "0123 456 789", True),
        ("007-12345", "07-12345", True),
        ("00 41 123", "041 123", False),
        ("0041 123 45 67", "0411234567", False),
        ("001-969234519", "01-969234519", True),
        ("00123456789", "0123 456 789", True),
        ("0041.500 000", "041.500000", True),
        ("00712345", "07-12345", True),
        ("0012345678", "0123456789", False),
        ("00(41) 123", "041 123", False),
        ("0041(0) 123 45 67", "041 123 45 67", False),
        ("0041(123) 45 67", "041 123 45 67", False),
        ("0041(0)41 123 45 67", "041 123 45 67", True),
        ("0041-(0)123 45 67", "041 123 45 67", False),
        ("0041.(0)123 45 67", "041 123 45 67", False),
        ("0041/(0)123 45 67", "041 123 45 67", False),
        ("0041-(0)41 123 45 67", "041 123 45 67", True),
        ("+41(0) 123", "041 123", False),
        ("+41 0123", "041 123", False),
        ("0041 0123", "041 123", False),
        ("00-41(0) 123", "041 123", False),
        ("00-41 123", "041 123", False),
        ("00-41 123", "0-41 123", True),
        ("+41(0) 0123", "041 0123", False),
        ("+41 00123", "041 0123", False),
        ("0041 00123", "041 0123", False),
        ("+41 41 0123", "041 0123", True),
        ("+1.01.2027", "01.1.2027", True),
        ("001.01.2027", "01.1.2027", True),
        ("005/1/01", "05/1/1", True),
        ("+27/02/7", "02/7/27", True),
        ("00606", "06006", True),
        ("+1.50", "01.5", True),  # a decimal with a sign
        ("+5.00", "05", True),
        ("+12.00", "012", True),
        ("+41.00", "041", True),
        ("+2027-01-02", "02.01.2027", True),
        ("+1/02/2027", "01/2/2027", True),
        ("+7.02.2027", "07.2.2027", True),
        ("+41(0)41 123", "041 123", True),
        ("+41 041 123", "041 123", True),
        ("0041(41) 123 45 67", "041 123 45 67", True),
        ("+36 12", "06", False),
        ("+36 21", "06 1", False),
        ("+36 1", "06 1", True),
        ("+36 06 20 123 4567", "06 20 123 4567", True),
        ("+36 20 123 4567", "06 20 123 4567", True),
        ("+36201234567", "06201234567", True),
        ("0036 20 123 4567", "06 20 123 4567", True),
        ("+36 1 234 5678", "06 1 234 5678", True),
        ("+36 62 123 456", "06 62 123 456", True),
        ("+36 20 123 456", "06 20 123 4567", False),
        ("0036 1 234 567", "06 1 234 5678", False),
        ("+36 123 456", "06 62 123 456", False),
        ("+41 79 123 45 67", "41791234567", True),
        ("+41 79 123 45 67", "041791234567", False),  # a zero before the country code is no writing of it
    ]
    pairs = json.dumps([case[:2] for case in cases])
    ran = subprocess.run(
        ["node", "-e", script, str(HELPER), pairs], env=node_env, capture_output=True, timeout=60, check=False
    )
    assert ran.returncode == 0, ran.stderr.decode()
    assert json.loads(ran.stdout) == [case[2] for case in cases]


@pytest.mark.parametrize(
    ("target", "before"), [("#short", None), ("#short", "#former"), ("#code", "#cut"), ("#code", "#squeeze")]
)
def test_a_field_that_takes_only_a_part_of_a_vault_secret_is_left_empty(
    fresh: Helper, site: str, target: str, before: str | None
) -> None:
    fresh.call("browser_navigate", url=f"{site}/fields")
    if before is not None:
        fresh.call("browser_click", target=before)
    typed = fresh.call("browser_type", target=target, secret=sealed(fresh, site, "Canary-Value-42"))
    assert typed["ok"] is False
    assert "takes fewer characters" in typed["error"]
    assert not [part for part in ("Canar", "ranaC") if part in json.dumps(typed)]
    assert 'value="' not in typed["snapshot"]


@pytest.mark.parametrize(
    ("does", "value", "kept"),
    [
        ("#group", "12", True),
        ("#group", "123", False),
        ("#first", "a-b", True),
        ("#first", "-a-b", False),
        ("#discard", "a-b", False),
    ],
)
def test_what_a_field_holds_makes_up_for_no_other_character_of_a_vault_secret(
    fresh: Helper, site: str, does: str, value: str, kept: bool
) -> None:
    """`#group` keeps two characters and adds a hyphen, so the text is as long as the value it cut; `#first` drops a
    hyphen at the start, `#discard` everything."""
    fresh.call("browser_navigate", url=f"{site}/fields")
    fresh.call("browser_click", target=does)
    typed = fresh.call("browser_type", target="#code", secret=sealed(fresh, site, value), submit=True)
    assert typed["ok"] is kept, typed["error"]
    assert kept or "takes fewer characters" in typed["error"]
    assert ("Sent" in typed["snapshot"]) is kept  # a part is found before anything is submitted
    told = fresh.call("browser_click", target="#tell")
    assert ("It is \u2022\u2022\u2022\u2022" in told["snapshot"]) is kept  # the field holds it, or nothing


def test_what_the_page_keeps_of_a_refused_text_is_masked(fresh: Helper, site: str) -> None:
    """The field is emptied, but the page still shows what stood in it: as long as the value, and under 4 characters."""
    fresh.call("browser_navigate", url=f"{site}/fields")
    fresh.call("browser_click", target="#group")
    fresh.call("browser_click", target="#echo")
    typed = fresh.call("browser_type", target="#code", secret=sealed(fresh, site, "123"))
    assert typed["ok"] is False
    assert "It was \u2022\u2022\u2022\u2022" in typed["snapshot"]
    assert "12-" not in json.dumps(typed)


@pytest.mark.parametrize("address", ["hans@m\u00fcller.ch", "abc@\u4f8b\u3048\u3002\u30c6\u30b9\u30c8"])
def test_a_field_for_an_address_keeps_one_of_an_international_domain(fresh: Helper, site: str, address: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/fields")
    typed = fresh.call("browser_type", target="#mail", secret=sealed(fresh, site, address))
    assert typed["ok"] is True, typed["error"]
    told = fresh.call("browser_click", target="#written")
    assert "It is \u2022\u2022\u2022\u2022" in told["snapshot"]
    assert "xn--" not in json.dumps([typed, told])  # the browser writes the domain so


def test_the_name_of_a_download_is_masked_and_in_no_path(fresh: Helper, site: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/fields")
    fresh.call("browser_type", target="#code", secret=sealed(fresh, site, "Canary-Value-42"))
    saved = fresh.call("browser_download", target="text=Save")
    assert saved["ok"] is True, saved["error"]
    assert "Canary" not in json.dumps(saved)
    assert saved["file"]["name"] == "\u2022\u2022\u2022\u2022.txt"
    assert Path(saved["file"]["path"]).read_bytes() == DOWNLOAD


@pytest.mark.parametrize("target", ["#user", "#pw"])
def test_a_browser_that_took_a_vault_secret_runs_no_expression(fresh: Helper, site: str, target: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/signup")
    refused = fresh.call("browser_type", target=target, secret=sealed(fresh, "https://shop.example"))
    assert refused["ok"] is False
    assert fresh.call("browser_navigate", url=f"{site}/signup")["ok"] is True
    assert fresh.call("browser_type", target=target, secret=sealed(fresh, site))["ok"] is True

    def refuses() -> bool:
        answer = fresh.call("browser_evaluate", expression="1")
        return answer["ok"] is False and "close the browser and open it again" in answer["error"]

    assert refuses()
    fresh.call("browser_navigate", url=f"{site}/second")
    assert refuses()
    back = fresh.call("browser_navigate", history="back")
    assert unseen(back)
    assert refuses()
    fresh.call("browser_tabs", action="new", url=f"{site}/second")
    fresh.call("browser_tabs", action="close", index=0)
    assert refuses()


def test_a_browser_that_ran_an_expression_takes_no_vault_secret(fresh: Helper, site: str) -> None:
    def refuses() -> bool:
        answer = fresh.call("browser_type", target="#pw", secret=sealed(fresh, site))
        return answer["ok"] is False and "close the browser and open it again" in answer["error"]

    fresh.call("browser_navigate", url=f"{site}/signup")
    assert fresh.call("browser_evaluate", expression="(() => { throw new Error('boom') })()")["ok"] is False
    assert refuses(), "an expression that fails ran as well"
    fresh.call("browser_navigate", history="reload")
    assert refuses()
    fresh.call("browser_tabs", action="new", url=f"{site}/signup")
    fresh.call("browser_tabs", action="close", index=0)
    assert refuses()
    fresh.restart()
    fresh.call("browser_navigate", url=f"{site}/signup")
    assert refuses(), "the profile outlives the helper"


def test_a_helper_that_starts_again_after_a_vault_secret_begins_with_an_empty_profile(fresh: Helper, site: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/signup")
    kept = fresh.state / "profile" / "kept"
    kept.touch()
    fresh.restart()
    fresh.call("browser_navigate", url=f"{site}/signup")
    assert kept.exists()
    assert fresh.call("browser_type", target="#pw", secret=sealed(fresh, site))["ok"] is True
    fresh.restart()
    assert fresh.call("browser_navigate", url=f"{site}/signup")["ok"] is True
    assert not kept.exists()
    assert fresh.call("browser_evaluate", expression="1")["ok"] is True


@pytest.mark.parametrize("where", ["open", "closed", "field", "upper", "parts", "frame", "option", "hint"])
def test_no_picture_shows_a_vault_secret_wherever_the_page_writes_it(fresh: Helper, site: str, where: str) -> None:
    fresh.call("browser_navigate", url=f"{site}/shows")
    assert fresh.call("browser_type", target="#pw", secret=sealed(fresh, site, "Canary-Value-42"))["ok"] is True
    assert fresh.call("browser_screenshot")["ok"] is True, "the field itself is covered"
    shown = fresh.call("browser_click", target=f"#{where}")
    assert shown["ok"] is True, shown["error"]
    assert "Canary" not in json.dumps(shown)
    shot = fresh.call("browser_screenshot")
    assert (shot["ok"], shot["file"]) == (False, None)
    assert "no screenshot is taken" in shot["error"]
    assert fresh.call("browser_snapshot", picture=True)["image"] is None


def test_a_check_for_humans_is_named_until_it_is_passed(helper: Helper, site: str) -> None:
    """ADR-100, ADR-5285: nothing here answers a check; every answer names one that is open."""
    assert helper.call("browser_navigate", url=f"{site}/")["human_check"] is None
    assert helper.call("browser_navigate", url=f"{site}/moment")["human_check"] == "page"
    assert helper.call("browser_navigate", url=f"{site}/checked", snapshot=False)["human_check"] == "widget"
    assert helper.call("browser_click", target="text=Pass")["human_check"] is None
    assert helper.call("browser_navigate", url=f"{site}/outer")["human_check"] == "widget"
    assert helper.call("browser_navigate", url=f"{site}/hidden")["human_check"] is None
    assert helper.call("browser_navigate", url=f"{site}/many")["human_check"] == "widget"  # hidden frames do not count
    assert helper.call("browser_navigate", url=f"{site}/full")["human_check"] == "widget"
    assert helper.call("browser_navigate", url=f"{site}/crowded")["human_check"] is None  # beyond the limit


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://a.test/login?x=1", "https://a.test"),
        ("https://A.test:443", "https://a.test"),
        ("https://a.test:8443/", "https://a.test:8443"),
        ("https://[::1]/", "https://[::1]"),
        ("https://b\u00fccher.test/", "https://xn--bcher-kva.test"),
        ("https://stra\u00dfe.test/", "https://xn--strae-oqa.test"),
        ("https://a.test\\@b.test/", "https://a.test"),
        ("http://a.test/", None),
        ("https:///", None),
        ("a.test", None),
    ],
)
def test_the_origin_of_a_secret_is_the_browsers_own_reading(
    node_env: dict[str, str], url: str, origin: str | None
) -> None:
    script = """
const { newKeyPair, openSecret } = require(process.argv[1]);
const pair = newKeyPair();
process.stdout.write(pair.raw.toString('base64url') + '\\n');
process.stdin.once('data', (sealed) => {
  let found = null;
  try { found = openSecret(pair, sealed.toString().trim()).origin; } catch (error) { found = null; }
  process.stdout.write(JSON.stringify(found) + '\\n');
  process.exit(0);
});
"""
    with subprocess.Popen(
        ["node", "-e", script, str(HELPER)], env=node_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as ran:
        assert ran.stdin is not None
        assert ran.stdout is not None
        key = ran.stdout.readline().decode().strip()
        ran.stdin.write(seal_secret(key, Secret(url, "x")).encode() + b"\n")
        ran.stdin.flush()
        assert json.loads(ran.stdout.readline()) == origin


def test_every_form_of_a_secret_is_masked_also_one_that_a_limit_cut(node_env: dict[str, str]) -> None:
    script = """
const { maskSecrets, secretForms } = require(process.argv[1]);
const value = process.argv[2];
const forms = secretForms(value);
const seen = [value, JSON.stringify(value), JSON.stringify(JSON.stringify(value)), encodeURIComponent(value),
  new URLSearchParams({ v: value }).toString(), Buffer.from(value).toString('base64'),
  Buffer.from(value).toString('base64url')].map((form) => maskSecrets('a ' + form + ' b', forms));
const legacy = (text) => maskSecrets(text, forms);
const cut = [value.slice(0, 12) + '\u2026', 'x ' + value.slice(0, 9)].map((form) => maskSecrets(form, forms));
const charsets = [legacy('pw=Pw%221+%3C%26%2B%FC%2FCANARY-42'), legacy('pw=Pw%221+%3C%26%2B%A8%B9%2FCANARY-42')];
console.log(JSON.stringify({ charsets, seen, cut, kept: maskSecrets('a page without it\u2026', forms) }));
"""
    ran = subprocess.run(
        ["node", "-e", script, str(HELPER), CANARY], env=node_env, capture_output=True, timeout=60, check=False
    )
    assert ran.returncode == 0, ran.stderr.decode()
    found = json.loads(ran.stdout)
    encoded = base64.b64encode(CANARY.encode()).decode()
    for text in (*found["seen"], *found["cut"]):
        assert "\u2022\u2022\u2022\u2022" in text
        assert not any(part in text for part in ("Pw", "CANARY", encoded[:8])), text
    # the address of a form in windows-1252, and in a character set the helper does not know
    assert found["charsets"] == [
        "pw=\u2022\u2022\u2022\u2022",
        "pw=\u2022\u2022\u2022\u2022%A8%B9\u2022\u2022\u2022\u2022",
    ]
    assert found["kept"] == "a page without it\u2026"
