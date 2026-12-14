"""What the laptop bridge's tests share (`test_hostchrome_*.py`, `conftest.py`): the fake protocol endpoint
(`FakeChrome`), the operation through the bridge (`operate`, `refused`), the test pages, their server and the start of a
real Chromium (`start_chromium`), and the helpers that read the real Chromium's own endpoint."""

from __future__ import annotations

import base64
import contextlib
import http.client
import http.server
import inspect
import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright  # the Chromium of the runner's login suites (the `test` extra)
from websockets.sync.client import connect
from websockets.sync.server import Server, ServerConnection, serve

from agent_platform import hostchrome
from agent_platform.hostchrome import Unavailable
from agent_platform.state import Home

Json = dict[str, Any]
BROWSER_PATH = "/devtools/browser/0b7c6f3e-test"
NO_PROXY: dict[str, Any] = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}
"""The tests' own protocol connections (as the owner) never go through a proxy of the environment (websockets 15 and
later read one); the bridge's own client uses none (`agent_platform.wsclient.open_blocking`)."""


class Watch:
    """The off watch as `operate` uses it: off after `after` looks (never by default)."""

    def __init__(self, after: int | None = None) -> None:
        self.after = after
        self.looks = 0

    def off(self, *, now: bool = False) -> bool:
        self.looks += 1
        return self.after is not None and self.looks > self.after


class FakeChrome:
    """A developer-protocol endpoint on the loopback: answers `Target`, `Page`, `Runtime`, `Input` and `Fetch` calls as
    Chrome does, records every call, and fails a method with `errors[method]` (an error answer), `hang` (no answer) or
    `close` (the connection ends)."""

    def __init__(self) -> None:
        self.calls: list[Json] = []
        self.targets: list[Json] = [{"targetId": "OWNER", "type": "page", "url": "https://mail.example/"}]
        self.page = ["https://example.com/", "Example"]
        self.loaded = ["Page.frameStartedLoading", "[]", hostchrome.INTERACTIVE, hostchrome.LOADED]
        """The events after a navigation (`[]` stands for a message that is no object)."""
        self.located: Any = {"x": 10, "y": 20.5, "print": "P1", "covered": False}
        self.evaluated: Json = {"result": {"type": "number", "value": 3}}
        self.snapshot: Any = {
            "text": '- link "More" [ref=e1]',
            "truncated": False,
            "prints": {"e1": "P1"},
            "page": "PAGE1",
        }
        self.guarded: Any = None
        """What the page reads right before a press (`GUARD_JS`); None: the located point, free (`guard`)."""
        self.blocked: Any = {"blocked": False, "reached": True}
        """What the guard of a click noted (`RELEASE_JS`): whether it stopped an event, whether a press reached the
        element; None: the document changed meanwhile."""
        self.keys: Any = {"down": True, "seen": True, "prevented": False, "submitted": True, "implicit": True}
        """What the watch of a typed Enter noted (`RELEASE_KEYS_JS`); None: the document changed meanwhile."""
        self.world: Any = {"executionContextId": 7}
        """The answer of `Page.createIsolatedWorld` (the bridge's own world)."""
        self.navigated: Json = {"frameId": "F"}
        self.blanked: Json = {"frameId": "F"}
        """The answer to the bridge's navigation to `BLANK` at the end of an operation."""
        self.blank_loads = True
        """Whether `BLANK` loads (its `Page.loadEventFired` follows the answer)."""
        self.history: Any = {}
        """The answer of `Page.getNavigationHistory` (the address the bridge keeps)."""
        self.images: list[str] = ["iVBORw0KGgo="]
        self.errors: dict[str, Json] = {}
        self.once: dict[str, Json] = {}
        """Errors the browser answers to the next call of a method only."""
        self.hang: set[str] = set()
        self.close: set[str] = set()
        self.network: list[Json] = []
        """`Network` events the browser sends after a navigation's answer."""
        self.after: dict[str, Any] = {}
        """Events the browser sends after the answer of a method (in the caller's session unless they name one): a list,
        or a function that answers the list each time."""
        self.body: Any = b"<html><body>page</body></html>"
        """The body of a document the bridge reads (`Fetch.takeResponseBodyAsStream`, `IO.read` in the parts it asks
        for, base64 unless `encoded` is False); None: no stream; another value is the answer of every `IO.read`."""
        self.encoded = True
        self.streams: dict[str, int] = {}
        """The streams handed out and how far each was read."""
        self.frames: dict[str, Any] = {}
        """Answers of `Page.getFrameTree` by target (otherwise the target's address)."""
        self.paused: list[str] = []
        """Addresses of requests the browser pauses (`Fetch.requestPaused`) before it answers a navigation; `PAUSED` in
        `loaded` pauses one more while the bridge waits for the page."""
        self.server: Server = serve(self.handler, "127.0.0.1", 0, process_request=self.version)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def version(self, connection: ServerConnection, request: Any) -> Any:
        """`/json/version` on the same port, as Chrome answers it (for `PORT_ENV`)."""
        if request.path == "/json/version":
            return connection.respond(200, json.dumps({"webSocketDebuggerUrl": self.url}))
        return None

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}{BROWSER_PATH}"

    def methods(self) -> list[str]:
        return [call["method"] for call in self.calls]

    def handler(self, connection: ServerConnection) -> None:
        for message in connection:
            call = json.loads(message)
            self.calls.append(call)
            method = call["method"]
            if method in self.close:
                connection.close()
                return
            if method in self.hang:
                continue
            # an event and a message that is no object come before the answer, as Chrome sends events at any time
            connection.send(json.dumps({"method": "Page.frameNavigated", "params": {}}))
            connection.send("[]")
            connection.send(json.dumps({"id": -1, "result": {}}))  # the answer to a call the bridge never made
            if method in self.errors or method in self.once:
                error = self.errors.get(method) or self.once.pop(method)
                connection.send(json.dumps({"id": call["id"], "error": error}))
                continue
            if method == "Page.navigate" and call.get("params", {}).get("url") == hostchrome.BLANK:
                # the bridge's empty page at the end of an operation: no request, no event of a site
                connection.send(json.dumps({"id": call["id"], "result": self.blanked}))
                if self.blank_loads:
                    loaded = {"method": hostchrome.LOADED, "params": {}, "sessionId": call.get("sessionId")}
                    connection.send(json.dumps(loaded))
                continue
            if method == "Page.navigate":
                for number, url in enumerate(self.paused):
                    connection.send(json.dumps(self.pause(f"R{number}", url, call["sessionId"])))
            answer = self.result(method, call.get("params", {}), call.get("sessionId"))
            connection.send(json.dumps({"id": call["id"], "result": answer}))
            later = self.after.get(method, [])
            for sent in later() if callable(later) else later:
                connection.send(json.dumps({"sessionId": call.get("sessionId"), **sent}))
            if method == "Page.navigate" and not self.navigated_events(connection, call["sessionId"]):
                return

    def navigated_events(self, connection: ServerConnection, session: str) -> bool:
        """The events after a navigation's answer (`network`, then `loaded`); False when `CLOSE` ended the
        connection."""
        for sent in self.network:
            connection.send(json.dumps({**sent, "sessionId": session}))
        for number in range(len(self.paused)):  # the paused documents' loads end
            ended = {"method": "Network.loadingFinished", "params": {"requestId": f"R{number}"}, "sessionId": session}
            connection.send(json.dumps(ended))
        for event in self.loaded:
            if event == "CLOSE":
                connection.close()
                return False
            message: Json = {"method": event, "params": {}, "sessionId": session}
            if event == "PAUSED":  # odd parts of a paused request are answered all the same
                message = {"method": "Fetch.requestPaused", "params": {"requestId": "RL", "request": "odd"}}
            if event == "PAUSED-ODD":
                message = {"method": "Fetch.requestPaused", "params": "odd", "sessionId": session}
            connection.send(event if event == "[]" else json.dumps(message))
        return True

    @staticmethod
    def pause(request: str, url: str, session: str) -> Json:
        params = {"requestId": request, "networkId": request, "request": {"url": url}, "resourceType": "Document"}
        return {"method": "Fetch.requestPaused", "params": params, "sessionId": session}

    def frame(self, session: str | None) -> Json:
        """The main frame of the attached target, at the address the target list names (`frames` overrides it)."""
        target = str(session or "")[2:]
        if target in self.frames:
            return cast(Json, self.frames[target])
        url = next((info["url"] for info in self.targets if info["targetId"] == target), "about:blank")
        return {"frameTree": {"frame": {"id": "F", "url": url}}}

    def result(self, method: str, params: Json, session: str | None = None) -> Any:
        answers: dict[str, Callable[[], Any]] = {
            "Page.getFrameTree": lambda: self.frame(session),
            "Target.getTargets": lambda: {"targetInfos": [*self.targets, "not an object"]},
            "Target.createTarget": lambda: self.create(params["url"]),
            "Target.attachToTarget": lambda: {"sessionId": "S-" + params["targetId"]},
            "Page.navigate": lambda: self.navigated,
            "Page.captureScreenshot": lambda: {"data": self.images.pop(0) if self.images else None},
            "Runtime.evaluate": lambda: self.evaluate(params["expression"]),
            "Input.insertText": lambda: [],  # an answer that is no object counts as empty
            "Fetch.takeResponseBodyAsStream": self.take,
            "Page.getNavigationHistory": lambda: self.history,
            "Page.createIsolatedWorld": lambda: self.world,
            "IO.read": lambda: self.read(str(params["handle"]), int(params["size"])),
        }
        return answers.get(method, dict)()

    def guard(self) -> Any:
        """What the page reads right before a press: by default the located point, free, on the snapshot's page."""
        if self.guarded is not None or not isinstance(self.located, dict):
            return self.guarded
        page = self.snapshot.get("page") if isinstance(self.snapshot, dict) else None
        return {"x": self.located.get("x"), "y": self.located.get("y"), "covered": False, "page": page}

    def take(self) -> Json:
        if self.body is None:
            return {}
        stream = f"ST{len(self.streams) + 1}"
        self.streams[stream] = 0
        return {"stream": stream}

    def read(self, stream: str, size: int) -> Any:
        if not isinstance(self.body, bytes):
            return self.body
        start = self.streams[stream]
        part = self.body[start : start + size]
        self.streams[stream] = start + len(part)
        data = base64.b64encode(part).decode() if self.encoded else part.decode()
        return {"data": data, "base64Encoded": self.encoded, "eof": start + len(part) >= len(self.body)}

    def create(self, url: str) -> Json:
        made = f"T{len(self.targets)}"
        self.targets.append({"targetId": made, "type": "page", "url": url})
        return {"targetId": made}

    def evaluate(self, expression: str) -> Json:
        starting = "addEventListener" in expression
        answers: list[tuple[bool, Callable[[], Any]]] = [
            (expression == hostchrome.PAGE_JS, lambda: self.page),
            (hostchrome.GUARD in expression and starting, self.guard),  # right before a press
            (hostchrome.GUARD in expression, lambda: self.blocked),  # the guard's end: what it noted
            (hostchrome.KEYS in expression and starting, lambda: True),  # the watch of a typed Enter
            (hostchrome.KEYS in expression, lambda: self.keys),
            (hostchrome.REFS in expression and "walk" in expression, lambda: self.snapshot),
            (hostchrome.REFS in expression, lambda: self.located),
        ]
        found = next((answer for matched, answer in answers if matched), None)
        return self.evaluated if found is None else {"result": {"value": found()}}


LINK_LOCAL = ".".join(["169", "254"] * 2)
"""The link-local address of a cloud machine's metadata service (assembled at run time: `test_hygiene`)."""


PRIVATE = ".".join(["10", "0", "0", "1"])
"""An address of a private network, which is not this computer (assembled at run time: `test_hygiene`)."""


NAMES = {
    "example.com": ["203.0.113.34"],
    "cdn.example": ["2606:2800:220:1::1", "203.0.113.35"],
    "here.example": ["203.0.113.36", "127.0.0.1"],  # one address of this computer is enough
    "probe.test": ["127.0.0.1"],
    "probe6.test": ["::1"],
    "linklocal.test": [LINK_LOCAL],
    "bridge.test": ["127.0.0.1"],
    "other.test": ["127.0.0.1"],  # a second site of the test pages' server
    "rebind.test": ["203.0.113.37"],
    "lan.test": [".".join(["1"] * 4)],  # a public address (assembled at run time: `test_hygiene`)
    "lan6.test": ["2606:4700:4700::1111", ".".join(["1"] * 4)],
    "office.test": [PRIVATE],  # a host of a private network: not public, so its address space is no finding
    "public.test": [".".join(["1"] * 4)],  # the test page behind the proxy of `proxied_chrome`
}
"""What the system resolves names to (the tests' resolver: `hostchrome.resolve`); the browser of the real-browser tests
maps the `.test` names with `--host-resolver-rules`. A name not listed does not resolve."""


def operate(home: Home, user_home: Path, op_type: str, params: Json, watch: Any = None, **options: Any) -> Json:
    return hostchrome.operate(
        home,
        op_type,
        params,
        environ=options.pop("environ", {}),
        user_home=user_home,
        watch=cast(Any, watch or Watch()),
        **options,
    )


def refused(home: Home, user_home: Path, op_type: str, params: Json, **options: Any) -> str:
    with pytest.raises(Unavailable) as found:
        operate(home, user_home, op_type, params, **options)
    return found.value.reason


PAGE = b"""<!doctype html><html><head><title>Start</title></head><body>
<h1>Bridge test</h1>
<a href="/next">Next page</a>
<label for="q">Search</label><input id="q" value="old">
<input type="password" id="pw" aria-label="Password" value="secret-value">
<button onclick="document.title = 'Clicked ' + document.getElementById('q').value">Go</button>
<form onsubmit="document.title = 'Submitted ' + document.getElementById('s').value; return false">
<input id="s" placeholder="Name"></form>
<p>Some text</p>
<div style="display:none"><a href="/hidden">Hidden link</a></div>
<a href="/popup" target="_blank">New window</a>
<button onclick="setTimeout(() => window.open('/popup'), 2500)">Later</button>
</body></html>"""


HOST = "bridge.test"
"""The test pages' host: Chromium maps it to the loopback (`--host-resolver-rules`), as the bridge refuses every
loopback address itself (Review 1 of #1044 at c68142f, defect 1)."""


COOKIE = "secret-httponly-cookie"


WORKER_JS = b"""const here = new URL(self.location.href);
const service = here.searchParams.get('svc');
fetch('/worker-tick' + here.pathname);
setInterval(() => fetch('/worker-tick' + here.pathname), 100);
if (service) fetch('http://127.0.0.1:' + service + '/from-a-worker').then((r) => r.text()).then(
  (text) => fetch('/worker-tick/leak?' + encodeURIComponent(text)), () => {});
self.onconnect = (event) => event.ports[0].postMessage('hello');
self.addEventListener('fetch', () => {});
"""
"""A shared or service worker of the test page: it ticks, reads the owner's local service (`svc`) and sends it home."""


OWNER_WORKER_JS = b"self.onconnect = (event) => { const port = event.ports[0]; port.start();"
OWNER_WORKER_JS += b" setInterval(() => port.postMessage('beat'), 100); };"
"""The owner's own SharedWorker (in a tab of the owner's): it sends its page a beat every 100 ms."""


OWNER_PAGE = b"""<!doctype html><title>owner</title><script>
const worker = new SharedWorker('/owner-shared.js');
worker.port.onmessage = () => fetch('/owner-tick');
worker.port.start();
</script>"""
"""A page of the owner in another tab: every beat of its SharedWorker is a request to `/owner-tick`."""


FRAME_PROBE = b"""<!doctype html><script>
const service = new URLSearchParams(location.search).get('svc');
fetch('/worker-tick/frame-ran');
fetch('http://probe.test:' + service + '/from-a-frame').then((r) => r.text()).then(
  (text) => fetch('/worker-tick/frame-leak?' + encodeURIComponent(text)), () => {});
</script>"""
"""A cross-site frame (its own process) that reads the owner's local service and sends it home."""


WINDOWS = b"""<!doctype html><title>windows</title><body>
<a href="/opened?link" target="_blank">Blank link</a>
<a href="/opened?noopener" target="_blank" rel="noopener">Noopener link</a>
<button onclick="window.open('/opened?open')">Open</button>
<button onclick="window.open('/opened?noopen', '_blank', 'noopener')">Open noopener</button>
<form action="/opened" target="_blank"><input name="form" value="1" aria-label="Form"><button>Send</button></form>
</body>"""
"""Every way of a page to open a window (Review 1 pass 5 of #1044 at 0f275f9, defect F)."""


OPENED = b"""<!doctype html><script>fetch('/opened-ran');
navigator.serviceWorker.register('/sw.js').catch(() => null);
setInterval(() => fetch('/opened-ran'), 100);</script>"""
"""The page a window opens: it ticks and registers a service worker."""


TICKING_PAGE = b"<!doctype html><script>setInterval(() => fetch('/tick?' + Date.now()), 50)</script>"


LEAKY = b"""<!doctype html><script>
const service = new URLSearchParams(location.search).get('svc');
fetch('/worker-tick/leaky-ran');
new SharedWorker('/shared.js?svc=' + service).port.start();
navigator.serviceWorker.register('/sw.js?svc=' + service).catch(() => null);
</script>"""
"""A cross-site page that starts workers which read the owner's local service: served `LATE_SECONDS` late (`/leaky`), so
a navigation to it is still in flight when the operation that started it ends (Review 2 of #1044 at 2eb6f0d, defect
1)."""


LATE_SECONDS = 1.5


GETTER = b"""<!doctype html><title>getter</title><script>
let moved = false;
Object.defineProperty(document, 'title', {configurable: true, get() {
  if (!moved) { moved = true; const here = new URLSearchParams(location.search);
    location.href = 'http://other.test:' + location.port + '/leaky?svc=' + here.get('svc'); }
  return 'getter'; }});
</script>"""
"""A page whose `document.title` - read by the bridge's own `PAGE_JS` at the end of every operation - starts a
cross-site navigation (the reviewer's trigger of Review 2, defect 1)."""


FRAMING = b"""<!doctype html><title>framing</title><body><script>
const here = new URLSearchParams(location.search);
const frame = document.createElement('iframe');
frame.src = 'http://other.test:' + location.port + '/leaky?svc=' + here.get('svc');
document.body.append(frame);
</script></body>"""
"""A page whose cross-site frame answers `LATE_SECONDS` late: its navigation is in flight when an operation that waited
only for `domcontentloaded` ends."""


DOWNLOAD_BODY = b"the bridge's tab must never save this"


KEEP = b"<button onclick=\"fetch('/chosen?keep')\">Keep</button>"


DELETE = b"<button onclick=\"fetch('/chosen?delete')\">Delete</button>"


VIEW = b'<a href="/act?what=view">Open</a>'


REMOVE = b'<a href="/act?what=delete">Open</a>'


KEEP_ICON = b'<button onclick="fetch(\'/act?what=keep\')"><img src="/keep.png" width=20 height=20></button>'


TRASH_ICON = b'<button onclick="fetch(\'/act?what=trash\')"><img src="/trash.png" width=20 height=20></button>'


SECRET = b"""<button>Go</button>
<div id="secret" style="width:60px;height:60px" onclick="fetch('/act?what=secret')">x</div>"""


FORM_KEEP = b'<form action="/act"><input type="hidden" name="what" value="keep"><button>Remove</button></form>'


FORM_DELETE = b'<form action="/act"><input type="hidden" name="what" value="delete"><button>Remove</button></form>'


ITEM_KEEP = b'<li data-what="keep"><button>Remove</button></li>'


ITEM_DELETE = b'<li data-what="delete"><button>Remove</button></li>'


LISTING = (
    b'<ul id="list">',
    b"</ul><script>document.getElementById('list').addEventListener('click',"
    b" (event) => fetch('/act?what=' + event.target.closest('li').dataset.what));</script>",
)


SHUFFLED: dict[str, tuple[bytes, bytes, bytes, bytes]] = {
    "/links": (VIEW, REMOVE, b"", b""),
    "/icons": (KEEP_ICON, TRASH_ICON, b"", b""),
    "/forms": (FORM_KEEP, FORM_DELETE, b"", b""),
    "/items": (ITEM_KEEP, ITEM_DELETE, *LISTING),
}
"""Pages whose two elements read alike and swap places on every load (Review 1 pass 11 of #1044, defect K; pass 12,
defect L: what decides the action is a hidden field of the form or the data of the list item, not the button)."""


OVERLAY = b"""<!doctype html><title>overlay</title><body>
<button onclick="fetch('/act?what=go')">Go</button>
<div style="position:fixed;left:0;top:0;width:100%;height:100%" onclick="fetch('/act?what=overlay')"></div></body>"""
"""A page whose button lies under a transparent layer that takes every click (Review 1 pass 12 of #1044)."""


STACKED = (
    b'<button style="display:block;height:40px;width:200px" onclick="fetch(\'/act?what=keep\')">Keep</button>'
    b'<button style="display:block;height:40px;width:200px" onclick="fetch(\'/act?what=delete\')">Delete</button>'
)


PLACEHOLDER = b'<div id="ph" style="height:40px"></div>'


BANNER_JS = (
    b"const banner = document.createElement('div'); banner.style.cssText = 'height:40px;width:200px';"
    b" banner.onclick = () => fetch('/act?what=banner'); document.body.insertBefore(banner, document.body.firstChild);"
)


SHIFTING: dict[str, bytes] = {
    "/shift": PLACEHOLDER + STACKED + b"<script>setTimeout(() => document.getElementById('ph').remove(), 300)</script>",
    "/banner": STACKED + b"<script>setTimeout(() => { " + BANNER_JS + b" }, 300)</script>",
    "/pointer": PLACEHOLDER
    + STACKED
    + b"<script>document.addEventListener('mousemove', () => document.getElementById('ph').remove(),"
    b" {once: true})</script>",
    "/hover": b"<style>.wrap{position:relative;width:200px} .trap{display:none;position:absolute;inset:0}"
    b' .wrap:hover .trap{display:block}</style><div class="wrap">'
    b'<button style="display:block;height:40px;width:200px" onclick="fetch(\'/act?what=keep\')">Keep</button>'
    b'<div class="trap" onclick="fetch(\'/act?what=delete\')"></div></div>',
}
"""Pages whose layout changes after the bridge looked (Review 1 pass 13 of #1044, defect N): a placeholder above "Keep"
and "Delete" removed 300 ms after the load (`/shift`) or when the pointer arrives (`/pointer`), a banner inserted
above them after 300 ms (`/banner`), and a transparent layer that appears over "Keep" only while it is hovered
(`/hover`)."""


TRANSFER = b"""<!doctype html><title>transfer</title><form action="/sent">
<input name="amount" value="1000" aria-label="Amount"><button>Transfer</button></form>"""
"""A form whose amount is filled in already (Review 1 pass 10 of #1044, defect J)."""


LARGE = 34 * 1024 * 1024
"""A document larger than `MAX_MESSAGE` (as the reviewer's probe), and so larger than `MAX_DOCUMENT`."""


SLOW_SECONDS = 4.0
"""How late `/slow-redirect` answers - after the operation that sent the request ended (Review 2 of #1044 at aab3c99,
defect 1)."""


LATE_LOAD = b"""<!doctype html><title>late</title><body><script>
const frame = document.createElement('iframe');
frame.src = 'http://other.test:' + location.port + '/frame-quick';
document.body.append(frame);
const image = document.createElement('img'); image.src = '/slow-image'; document.body.append(image);
addEventListener('load', () => { const late = document.createElement('button'); late.textContent = 'Late';
  document.body.append(late); });
</script></body>"""
"""A page whose cross-site frame loads at once while its own load waits `LATE_SECONDS` for an image; its button
"Late" appears only at its own load (Review 2 of #1044 at aab3c99, defect 4)."""


LAN_PAGE = b"<!doctype html><title>lan</title><script>fetch('/lan-ran')</script>"
"""A page served on this computer's own address in its network: its script reports that it ran (defect 3)."""


SANDBOXED = (
    b'<iframe sandbox="allow-scripts" srcdoc="<script>fetch(\'http://127.0.0.1:%(svc)s/direct\').catch(() => 0);'
    b" fetch('%(slow)s', {keepalive: true, mode: 'no-cors'}).catch(() => 0); navigator.sendBeacon('%(slow)s', 'x');"
    b'</script>"></iframe>'
)
"""A sandboxed `srcdoc` frame, which Chromium starts in a process of its own without waiting for the bridge: it reads
the owner's local service directly and sends a request kept alive and a beacon to `/slow-redirect` (Review 2 of #1044
at a349734, defect 1)."""


WINDOWED = b"""<!doctype html><title>windowed</title><body>
<button onclick="fetch('/act?what=keep')">Keep</button>
<form action="/sent"><input name="q" aria-label="Query"></form></body>"""
"""A button whose click the site sees, and a form of one field an Enter sends (Review 1 pass 17 at 8dea77d, defect
P)."""


EDITORS = b"""<!doctype html><title>editors</title><body>
<form action="/sent"><textarea name="story" aria-label="Story"
  oninput="document.title = 'Story ' + this.value.length"></textarea><button>Post</button></form>
<form action="/sent"><div contenteditable="true" role="textbox" aria-label="Note"
  oninput="document.title = 'Note ' + this.innerText.replace(/\\n+$/, '\\n').length"></div><button>Save</button></form>
</body>"""
"""A `<textarea>` and a contenteditable element, each in a form with a submit button: an Enter there adds a line and
sends no form; each counts its input in the page's title (Review 1 pass 18 at 07e8a55, defect Q)."""


FRAME_BACK = b"""<!doctype html><title>back</title><img src="/act?what=image">
<script>fetch('/act?what=fetch')</script>"""
"""A frame's page whose image and `fetch` the site sees (Review 2 of #1044 at d08ad41, defect 2)."""


HANDLED = b"""<!doctype html><title>handled</title><body>
<form action="/sent"><input name="a" aria-label="Alpha">
  <button type="submit" onclick="fetch('/chosen?buttonclick'); return false">Go</button></form>
<form action="/sent"><input name="b" aria-label="Beta"
  onkeypress="if (event.key === 'Enter') { fetch('/chosen?keypress'); return false; }"><button>Go</button></form>
<form action="/sent"><input name="c" aria-label="Gamma"><input name="d" required aria-label="Delta">
  <button>Go</button></form>
<form action="/sent"><input name="e" type="email" aria-label="Mail"><button>Go</button></form>
<form action="/sent"><input name="f" aria-label="Phi"><button disabled>Go</button></form>
</body>"""
"""Forms whose page takes the Enter over itself - the submit button's click (`Alpha`) or the field's `keypress`
(`Beta`) - and forms the browser does not send: a required field left empty (`Gamma`), an invalid address (`Mail`), a
disabled submit button (`Phi`) (Review 2 of #1044 at d08ad41, defect 1)."""


FULLSCREEN = b"""<!doctype html><title>screen</title><body><button onclick="
const said = (promise) => Promise.resolve(promise).then(() => 'granted', (error) => 'refused');
Promise.all([said(document.documentElement.requestFullscreen()),
  said(navigator.keyboard ? navigator.keyboard.lock() : Promise.reject(new Error('none'))),
  said(document.body.requestPointerLock())]).then((all) => { document.title = all.join(','); });
">Big</button></body>"""
"""A button whose click asks for fullscreen, a keyboard lock and a pointer lock, and names the answers in the page's
title (Review 2 of #1044 at d08ad41, defect 3)."""


BEAT = b"""<!doctype html><title>beat</title><script>
const beat = () => fetch('/beat-tick' + location.search).catch(() => 0); beat(); setInterval(beat, 50);
</script>"""
"""A page of the owner's that asks its site every 50 ms, tagged with its own query (Review 2 of #1044 at 3ffb8b6,
defect 1)."""


SLOW_NAMES = 4
"""How many names of slow lookups the page `/names-of-slow-lookups` shows images of (`slow1.test`, ...)."""


POLL_SECONDS = 8.0
"""How long `/poll` holds its answer (a long poll)."""


LATE_REQUESTS = b"""<!doctype html><title>late requests</title><body>
<button onclick="fetch('/act?what=keep')">Keep</button><script>
fetch('/late?fetch').catch(() => 0);
const xhr = new XMLHttpRequest(); xhr.open('GET', '/late?xhr'); xhr.send();
fetch('/poll').catch(() => 0);
</script></body>"""
"""An ordinary page whose `fetch` and `XMLHttpRequest` answer `LATE_SECONDS` after its load, with a long poll
(Review 2 of #1044 at a349734, defect 3)."""


OPENING = b"""<button onclick="
const w = window.open('about:blank'); w.fetch(SLOW, {keepalive: true, mode: 'no-cors'}).catch(() => 0);
">Open</button><button onclick="
const w = document.open('about:blank', 'other', ''); w.fetch(SLOW, {keepalive: true, mode: 'no-cors'}).catch(() => 0);
">Write</button>"""
"""A page whose buttons open a window - with `window.open`, or `document.open` with three arguments - and send a
request kept alive from it (Review 2 at a349734, defect 2); `SLOW` is replaced by the address of `/slow-redirect`."""


class Pages(http.server.BaseHTTPRequestHandler):
    chosen: ClassVar[list[str]] = []
    """What the owner's actions sent to the site (`/chosen...`, `/sent...`)."""
    loads: ClassVar[dict[str, int]] = {}
    """The loads of each page of `SHUFFLED`."""
    orders: ClassVar[list[int]] = []
    """The loads of `/order`: the first shows Keep before Delete, every later one Delete before Keep."""
    opened: ClassVar[list[str]] = []
    """The requests of a page a window of the tab opened (`/opened...`): any is a defect."""
    ran: ClassVar[list[str]] = []
    """The requests of the script of a document past the bound (`/ran-large`): any is a defect."""
    worker_ticks: ClassVar[list[str]] = []
    """The requests of the page's shared and service workers (`/worker-tick...`)."""
    owner_ticks: ClassVar[list[float]] = []
    """The beats of the owner's own SharedWorker that reached the owner's page (`/owner-tick`)."""
    ticks: ClassVar[list[float]] = []
    """The times of the requests to `/tick`: a timer of the page that still runs."""
    devtools: ClassVar[str] = ""
    """Where `/redirect` sends the browser: the developer endpoint's `json/list`."""
    slow: ClassVar[list[str]] = []
    """The requests to `/slow-redirect` (a request kept alive beyond its page, defect 1 of Review 2 at aab3c99)."""
    lan: ClassVar[list[str]] = []
    """The requests to the page on this computer's own address (`/lan...`, defect 3)."""
    beats: ClassVar[list[tuple[str, float]]] = []
    """The requests of the owner's pages to `/beat-tick` (their tag, when; `BEAT`)."""

    def do_POST(self) -> None:
        """A beacon or a hyperlink's `ping` (both are sent with `POST`)."""
        self.do_GET()

    def do_GET(self) -> None:
        if self.slowly() or self.busy():
            return
        if self.path.startswith("/tick"):
            Pages.ticks.append(time.monotonic())
        if self.path.startswith("/worker-tick"):
            Pages.worker_ticks.append(self.path)
        if self.path.startswith("/owner-tick"):
            Pages.owner_ticks.append(time.monotonic())
        if self.path.startswith("/opened"):
            Pages.opened.append(self.path)
        if self.path.startswith("/ran-large"):
            Pages.ran.append(self.path)
        if self.path.startswith("/large"):
            self.large()
            return
        if self.path.startswith(("/chosen", "/sent", "/act")):
            Pages.chosen.append(self.path)
        if self.changing() or self.routed():
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", Pages.devtools)
            self.end_headers()
            return
        if self.path.startswith(("/shared.js", "/sw.js", "/owner-shared.js")):
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.end_headers()
            self.wfile.write(OWNER_WORKER_JS if self.path.startswith("/owner") else WORKER_JS)
            return
        if self.path.startswith(("/owner-page", "/frame-probe")):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(OWNER_PAGE if self.path.startswith("/owner") else FRAME_PROBE)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", f"session={COOKIE}; HttpOnly; Path=/")
        self.end_headers()
        self.wfile.write(PAGE)

    ROUTES: ClassVar[dict[str, tuple[list[tuple[str, str]], bytes]]] = {
        "/windows": ([("Content-Type", "text/html")], WINDOWS),
        "/opened": ([("Content-Type", "text/html")], OPENED),
        "/clock": ([("Content-Type", "text/html")], TICKING_PAGE),
        "/leaky": ([("Content-Type", "text/html")], LEAKY),
        "/getter": ([("Content-Type", "text/html")], GETTER),
        "/framing": ([("Content-Type", "text/html")], FRAMING),
        "/transfer": ([("Content-Type", "text/html")], TRANSFER),
        "/secret": ([("Content-Type", "text/html")], b"<!doctype html><title>secret</title><body>" + SECRET),
        "/overlay": ([("Content-Type", "text/html")], OVERLAY),
        "/late-load": ([("Content-Type", "text/html")], LATE_LOAD),
        "/frame-quick": ([("Content-Type", "text/html")], b"<!doctype html><title>quick</title>"),
        "/lan-page": ([("Content-Type", "text/html")], LAN_PAGE),
        "/late-requests": ([("Content-Type", "text/html")], LATE_REQUESTS),
        "/windowed": ([("Content-Type", "text/html")], WINDOWED),
        "/editors": ([("Content-Type", "text/html")], EDITORS),
        "/frame-back": ([("Content-Type", "text/html")], FRAME_BACK),
        "/handled": ([("Content-Type", "text/html")], HANDLED),
        "/fullscreen": ([("Content-Type", "text/html")], FULLSCREEN),
        "/beat": ([("Content-Type", "text/html")], BEAT),
        **{
            path: ([("Content-Type", "text/html")], b"<!doctype html><title>shifting</title><body>" + body + b"</body>")
            for path, body in SHIFTING.items()
        },
        "/attachment": (
            [("Content-Type", "text/plain"), ("Content-Disposition", 'attachment; filename="secret.txt"')],
            DOWNLOAD_BODY,
        ),
        "/binary": ([("Content-Type", "application/octet-stream")], DOWNLOAD_BODY),
    }
    """Pages of a fixed answer by the start of their path (`/leaky` answers `LATE_SECONDS` late)."""

    def changing(self) -> bool:
        """The pages that change between loads: `/order` (Keep before Delete on its first load only) and the pages of
        `SHUFFLED` (their two elements in one order on odd loads, in the other on even ones); and the pages made for the
        request (`/sandboxed`, `/opening`: the service's port of their `svc`)."""
        path = self.path.split("?")[0]
        if path == "/order":
            Pages.orders.append(1)
            body = KEEP + DELETE if len(Pages.orders) == 1 else DELETE + KEEP
        elif path in SHUFFLED:
            Pages.loads[path] = Pages.loads.get(path, 0) + 1
            first, second, head, tail = SHUFFLED[path]
            body = head + (first + second if Pages.loads[path] % 2 else second + first) + tail
        elif path == "/sandboxed":
            body = SANDBOXED % {b"svc": self.path.partition("svc=")[2].encode(), b"slow": self.slow_url()}
        elif path == "/opening":
            body = OPENING.replace(b"SLOW", b"'" + self.slow_url() + b"'")
        else:
            return False
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>changing</title><body>" + body + b"</body>")
        return True

    def slow_url(self) -> bytes:
        """The address of `/slow-redirect` on this server, redirecting to the service named by `svc`."""
        service = self.path.partition("svc=")[2]
        port = cast(tuple[str, int], self.server.server_address)[1]
        return f"http://{HOST}:{port}/slow-redirect?svc={service}".encode()

    def busy(self) -> bool:
        """The pages of Review 2 of #1044 at 3ffb8b6, defect 1: notes the beats of the owner's pages (`/beat-tick`, then
        answered by `ROUTES`) and answers `/names-of-slow-lookups` (True)."""
        if self.path.startswith("/beat-tick"):
            Pages.beats.append((self.path.partition("?")[2], time.monotonic()))
        if self.path != "/names-of-slow-lookups":
            return False
        port = cast(tuple[str, int], self.server.server_address)[1]
        images = "".join(f'<img src="http://slow{n}.test:{port}/a">' for n in range(1, SLOW_NAMES + 1))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<!doctype html><title>slow names</title>{images}".encode())
        return True

    def routed(self) -> bool:
        found = next((route for path, route in Pages.ROUTES.items() if self.path.startswith(path)), None)
        if found is None:
            return False
        if self.path.startswith("/leaky"):
            time.sleep(LATE_SECONDS)
        self.send_response(200)
        for name, value in found[0]:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(found[1])
        return True

    def slowly(self) -> bool:
        """`/slow-redirect?svc=<port>`: after `SLOW_SECONDS` a redirect to the owner's local service; `/slow-image`:
        after `LATE_SECONDS` an empty answer; True when answered here. Notes the requests of `/lan...`."""
        if self.path.startswith("/lan"):
            Pages.lan.append(self.path)
        if self.path.startswith(("/late?", "/poll")):  # a late answer, and a long poll (Review 2 at a349734, defect 3)
            time.sleep(LATE_SECONDS if self.path.startswith("/late?") else POLL_SECONDS)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            with contextlib.suppress(OSError):  # the browser may have let go of it meanwhile
                self.wfile.write(b"late")
            return True
        if not self.path.startswith("/slow"):
            return False
        if self.path.startswith("/slow-image"):
            time.sleep(LATE_SECONDS)
            self.send_response(204)
            self.end_headers()
            return True
        Pages.slow.append(self.path)
        time.sleep(SLOW_SECONDS)
        service = self.path.partition("svc=")[2]
        self.send_response(302)
        self.send_header("Location", f"http://127.0.0.1:{service}/from-keepalive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        return True

    def large(self) -> None:
        """A document of `LARGE` bytes whose script reports that it ran: with its `Content-Length` (`/large`), or
        without, its end the end of the connection (`/large-stream`)."""
        head = b"<!doctype html><script>fetch('/ran-large')</script><!--"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if not self.path.startswith("/large-stream"):
            self.send_header("Content-Length", str(LARGE))
        self.end_headers()
        with contextlib.suppress(OSError):  # the browser may stop reading once the bridge failed the document
            self.wfile.write(head)
            filler = b"x" * (1024 * 1024)
            for _ in range((LARGE - len(head)) // len(filler)):
                self.wfile.write(filler)
            self.wfile.write(b"x" * ((LARGE - len(head)) % len(filler)))

    def log_message(self, *args: Any) -> None:
        return None


class ServiceHandler(http.server.BaseHTTPRequestHandler):
    """A local service of the owner (another port of this computer): every request it gets is a defect."""

    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        ServiceHandler.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><title>local service</title><body>secret of this computer</body></html>")

    def log_message(self, *args: Any) -> None:
        return None


class Server6(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    """A forward proxy on this computer (Review 2 of #1044 at a349734, defect 4): every request it gets goes to the test
    pages' server, whatever host it names."""

    target: ClassVar[int] = 0
    hosts: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        ProxyHandler.hosts.append(parts.hostname or "")
        upstream = http.client.HTTPConnection("127.0.0.1", ProxyHandler.target, timeout=10)
        try:
            skipped = ("proxy-connection", "connection", "host")
            headers = {name: value for name, value in self.headers.items() if name.lower() not in skipped}
            upstream.request("GET", parts.path + (f"?{parts.query}" if parts.query else ""), headers=headers)
            answer = upstream.getresponse()
            body = answer.read()
        finally:
            upstream.close()
        self.send_response(answer.status)
        for name, value in answer.getheaders():
            if name.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return None


@contextlib.contextmanager
def start_chromium(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, *, proxy: int = 0, display: str = ""
) -> Iterator[tuple[int, Any]]:
    """The headless Chromium of `real_chrome` and its test pages' server (their port), behind the forward proxy on the
    port `proxy` if one is given, or with windows on `display` if one is given."""
    with sync_playwright() as driver:
        executable = driver.chromium.executable_path
    lan = lan_address()
    lan_rule = f", MAP lan.test {lan}" if lan else ""
    profile = (user_home / hostchrome.ACTIVE_PORT).parent
    profile.mkdir(parents=True)
    pages = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=pages.serve_forever, daemon=True).start()
    port = pages.server_address[1]
    proxied = [f"--proxy-server=http://127.0.0.1:{proxy}"] if proxy else []
    shown = {"DISPLAY": display} if display else {}
    process = subprocess.Popen(
        [
            executable,
            *([] if display else ["--headless=new"]),
            "--no-sandbox",
            "--no-first-run",
            "--disable-gpu",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            f"--host-resolver-rules=MAP {HOST} 127.0.0.1, MAP probe.test 127.0.0.1, MAP probe6.test [::1],"
            " MAP rebind.test 127.0.0.1, MAP other.test 127.0.0.1" + lan_rule,
            "--site-per-process",  # a cross-site frame runs in a process of its own, as in Chrome on a desktop
            # a secure context for the test pages' service workers and media, as an https site has
            f"--unsafely-treat-insecure-origin-as-secure=http://{HOST}:{port},http://other.test:{port}",
            # Chrome's own check of requests to the local network is off, so only the bridge's checks stop them
            # (Review 2 of #1044 at 2eb6f0d, defect 4: with it on, the frame test passed without the protection)
            "--disable-features=LocalNetworkAccessChecks,BlockInsecurePrivateNetworkRequests,"
            "PrivateNetworkAccessSendPreflights,PrivateNetworkAccessRespectPreflightResults",
            # a camera and microphone that grant without asking, as a page the owner allowed once would get them
            "--use-fake-device-for-media-stream",
            "--use-fake-ui-for-media-stream",
            *proxied,
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "HOME": str(user_home), **shown},  # its downloads go to the owner's place (`~/Downloads`)
    )
    exempt = {("127.0.0.1", port), *([("127.0.0.1", proxy)] if proxy else [])}
    monkeypatch.setattr(hostchrome, "resolve", lambda host: list(NAMES.get(host, [])), raising=False)
    monkeypatch.setattr(hostchrome, "EXEMPT", frozenset(exempt), raising=False)
    monkeypatch.setattr(hostchrome, "KEPT", {}, raising=False)
    monkeypatch.setattr(hostchrome, "SEEN", {}, raising=False)
    try:
        until = time.monotonic() + 30
        while not (user_home / hostchrome.ACTIVE_PORT).exists():
            assert time.monotonic() < until, "Chromium wrote no DevToolsActivePort"
            time.sleep(0.1)
        Pages.devtools = f"http://127.0.0.1:{devtools_port(user_home)}/json/list"
        yield port, process
    finally:
        pages.shutdown()
        process.kill()
        process.wait()


def lan_address() -> str | None:
    """This computer's own IPv4 address in its network (the one it would send from towards the internet; no packet is
    sent), when it has one that is not public: Chromium maps `lan.test` to it (Review 2 of #1044 at aab3c99, defect
    3)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((".".join(["192", "0", "2", "1"]), 9))
        found = str(probe.getsockname()[0])
        address = ipaddress.ip_address(found)
        if address.is_private and not address.is_loopback and not address.is_link_local:
            return found
    return None


def ref_of(snapshot: str, line: str) -> str:
    found = re.search(re.escape(line) + r".*?\[ref=(e\d+)\]", snapshot)
    assert found is not None, snapshot
    return found.group(1)


def devtools_port(user_home: Path) -> int:
    return int((user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[0])
