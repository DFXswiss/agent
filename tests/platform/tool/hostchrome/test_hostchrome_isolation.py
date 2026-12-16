"""`host.browser.*` of the laptop bridge (ADR-904 section 4, stage S4b; `agent_platform.hostchrome`) in a real headless
Chromium (the one the runner's login suites use) started with its own profile, whose `DevToolsActivePort` the bridge
finds exactly as it finds the owner's Chrome: what the bridge's tab may reach and run - this computer's addresses and
the browser's own endpoint, requests kept alive beyond the page, windows, frames, workers, downloads, media - and that
the owner's own tabs and workers run on. The bridge's actions in the real Chromium are in
`test_hostchrome_actions.py`."""

from __future__ import annotations

import contextlib
import http.server
import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from websockets.sync.client import connect

from agent_platform import hostchrome, hostgate
from agent_platform.hostchrome import Unavailable
from agent_platform.state import Home
from agent_platform.wsclient import open_blocking

from .support import (
    COOKIE,
    DOWNLOAD_BODY,
    HOST,
    LATE_SECONDS,
    NO_PROXY,
    SLOW_SECONDS,
    Pages,
    ProxyHandler,
    ServiceHandler,
    devtools_port,
    lan_address,
    operate,
    ref_of,
    refused,
)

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
    Pages.ticks.clear()
    ServiceHandler.hits.clear()
    _activate(user_home, target)
    time.sleep(2.0)
    assert (len(Pages.ticks), ServiceHandler.hits) == (0, [])
    # the next operation works on the kept address
    page = operate(home, user_home, "host.browser.snapshot", {})
    assert (page["url"], page["title"]) == (real_chrome, "Start")
    assert '- heading "Bridge test" [level=1]' in page["snapshot"]
    # after `host off` nothing of it is left to show
    operate(home, user_home, "host.browser.evaluate", {"expression": planting, "snapshot": False})
    assert hostchrome.close_all(home, {}, user_home) is True
    Pages.ticks.clear()
    for page_id in _pages(user_home):
        _activate(user_home, page_id)
    time.sleep(2.0)
    assert (len(Pages.ticks), ServiceHandler.hits) == (0, [])


def _stopped_ticking() -> bool:
    """The page's timer has stopped: no request to `/tick` in the next second (after one for the last request on the
    way)."""
    time.sleep(0.3)
    before = len(Pages.ticks)
    time.sleep(1.0)
    return len(Pages.ticks) == before


def _ticking(home: Home, user_home: Path, real_chrome: str) -> str:
    """The bridge's tab on the test page (its target ID); no tick yet."""
    Pages.ticks.clear()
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
    assert Pages.ticks, "the expression's timer never ran"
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
    assert Pages.ticks, "the expression's timer never ran"
    assert target not in _pages(user_home)
    assert _stopped_ticking()
    # the next operation works in a new tab of its own
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    assert page["ok"] is True
    assert json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"] != target


def _urls(user_home: Path) -> list[str]:
    """The addresses of the real Chromium's open tabs."""
    listed = httpx.get(f"http://127.0.0.1:{devtools_port(user_home)}/json/list", timeout=5.0).json()
    return [str(page["url"]) for page in listed if page.get("type") == "page"]


def _bridge_url(home: Home, user_home: Path) -> str:
    """The address of the bridge's kept tab in the real Chromium (empty without one)."""
    target = json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"]
    listed = httpx.get(f"http://127.0.0.1:{devtools_port(user_home)}/json/list", timeout=5.0).json()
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
    listed = f"fetch('http://127.0.0.1:{devtools_port(user_home)}/json/list').then((r) => r.text(), (e) => 'error')"
    fetched = operate(home, user_home, "host.browser.evaluate", {"expression": listed, "snapshot": False})
    assert "webSocketDebuggerUrl" not in fetched.get("value", ""), fetched


def test_the_real_tab_never_reaches_the_browsers_own_endpoint(home: Home, user_home: Path, real_chrome: str) -> None:
    """Review 1 of #1044 at c68142f, defect 1, reproduced in real headless Chromium: at c68142f a `navigate` to
    `http://127.0.0.1:<port>/json/list` (or a `location` set by `evaluate`) put the bridge's tab at the endpoint's own
    origin, and the next `evaluate` read the `HttpOnly` cookie and every tab through the endpoint's WebSocket. Now the
    address is refused, the browser fails the tab's requests to it (a redirect, `location`, `fetch`), a tab moved there
    between operations is closed, and the page's script gets neither cookies nor tabs."""
    port = devtools_port(user_home)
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
    opened = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- link "New window"')})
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
    later = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Later"')})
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
    and the tab is gone at `host off` (`close_all`). The operation ends in one of the two ways `close_tab` knows: the
    tab is frozen and kept, or - when one of the timer's `fetch` calls (every 50 ms) is still on its way as the bridge
    lets go - it is closed at once and forgotten (`_settle`; Review 2 of #1044 at a349734, defect 3). Either way nothing
    runs on and no tab of the bridge is left after `host off`."""
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    Pages.ticks.clear()
    # the expression settles only after two of the timer's requests were answered: the timer ran before the freeze
    ticking = (
        "new Promise((resolve) => { let answered = 0; setInterval(() => fetch('/tick?' + Date.now())"
        ".then(() => { answered += 1; if (answered === 2) resolve(1); }), 50); })"
    )
    assert operate(home, user_home, "host.browser.evaluate", {"expression": ticking, "snapshot": False})["ok"] is True
    assert len(Pages.ticks) >= 2, "the timer never ran"
    assert _stopped_ticking()
    kept = (home.path / hostchrome.TAB_FILE).is_file()
    if kept:
        # frozen and kept: the same tab, still open until `host off` closes it
        assert str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"]) == target
        assert target in _pages(user_home)
    else:
        # closed with a `fetch` on its way: already gone, so `host off` has no tab to close
        assert target not in _pages(user_home)
    assert hostchrome.close_all(home, {}, user_home) is kept  # host off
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
    assert ServiceHandler.hits == []
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    fetching = f"fetch('http://probe.test:{port4}/x').then((r) => r.text(), (e) => 'error')"
    fetched = operate(home, user_home, "host.browser.evaluate", {"expression": fetching, "snapshot": False})
    assert fetched["value"] == '"error"'
    assert ServiceHandler.hits == []
    target = str(json.loads((home.path / hostchrome.TAB_FILE).read_text())["target"])
    url = f"http://rebind.test:{port4}/"
    assert refused(home, user_home, "host.browser.navigate", {"url": url}) == "failed"
    assert target not in _pages(user_home)
    assert not (home.path / hostchrome.TAB_FILE).exists()


def _workers(user_home: Path) -> list[str]:
    """The shared and service workers of the test page in the real Chromium."""
    listed = httpx.get(f"http://127.0.0.1:{devtools_port(user_home)}/json/list", timeout=5.0).json()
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
    Pages.worker_ticks.clear()
    blob = json.dumps(f"setInterval(() => fetch('{origin}/worker-tick/blob'), 100)")
    starting = (
        f"new SharedWorker('/shared.js?svc={port4}').port.start();"
        f" new SharedWorker(URL.createObjectURL(new Blob([{blob}], {{type: 'text/javascript'}})));"
        f" navigator.serviceWorker.register('/sw.js?svc={port4}').catch(() => null);"
        " new Promise((resolve) => setTimeout(resolve, 1500))"
    )
    operate(home, user_home, "host.browser.evaluate", {"expression": starting, "snapshot": False})
    time.sleep(2.0)
    assert Pages.worker_ticks == []
    assert ServiceHandler.hits == []
    assert [url for url in _workers(user_home) if HOST in url] == []
    counted = "navigator.serviceWorker.getRegistrations().then((found) => found.length)"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": counted, "snapshot": False})["value"] == "0"
    assert hostchrome.close_all(home, {}, user_home) is True  # host off
    time.sleep(1.0)
    assert Pages.worker_ticks == []
    assert [url for url in _workers(user_home) if HOST in url] == []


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
    Pages.worker_ticks.clear()
    registering = f"navigator.serviceWorker.register('/sw.js?svc={port4}').catch(() => null); 'started'"
    assert operate(home, user_home, "host.browser.evaluate", {"expression": registering, "snapshot": False})["ok"]
    time.sleep(3.0)
    assert Pages.worker_ticks == []
    assert ServiceHandler.hits == []
    assert _registrations(home, user_home) == "0"
    assert hostchrome.close_all(home, {}, user_home) is True  # host off
    time.sleep(1.0)
    assert Pages.worker_ticks == []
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
    Pages.owner_ticks.clear()
    port = devtools_port(user_home)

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
    while not Pages.owner_ticks and time.monotonic() < until:
        time.sleep(0.05)
    assert Pages.owner_ticks, "the owner's worker never beat"
    time.sleep(0.5)
    after = len(Pages.owner_ticks)
    time.sleep(1.0)
    assert len(Pages.owner_ticks) > after  # still beating after the operation


def test_a_cross_site_frame_of_the_real_tab_gets_the_checks(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Found with Review 1 pass 4 of #1044 (the reviewer's probe of frames): a frame of another site runs in a process
    of its own, whose requests the tab's own `Fetch` does not see - at ee5bd9b such a frame read the owner's local
    service. Now the frame is attached before it runs and gets the same checks: the service gets nothing."""
    port4, _ = service
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    Pages.worker_ticks.clear()
    frame = json.dumps(real_chrome.replace(HOST, "other.test").replace("/start", f"/frame-probe?svc={port4}"))
    framing = (
        f"new Promise((resolve) => {{ const f = document.createElement('iframe'); f.src = {frame};"
        " f.onload = () => setTimeout(resolve, 1000); document.body.append(f); })"
    )
    operate(home, user_home, "host.browser.evaluate", {"expression": framing, "snapshot": False})
    # the frame ran (Chrome's own local-network check is off in this browser, Review 2 at 2eb6f0d, defect 4), and
    # only the bridge's checks of the frame's requests kept it from the service
    assert "/worker-tick/frame-ran" in Pages.worker_ticks
    assert ServiceHandler.hits == []
    assert [path for path in Pages.worker_ticks if "leak" in path] == []


def test_a_document_past_the_bound_is_failed_and_never_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 5 of #1044 at 0f275f9, defect E, in real headless Chromium: at 0f275f9 the bridge read a document's
    body as one answer; for a document of 34 MiB that answer passed `MAX_MESSAGE`, the connection ended, and the browser
    let the paused document run as it was - without the policy, unwatched. Now a document past `MAX_DOCUMENT` is
    failed - by its `Content-Length`, or while its stream is read - and its script never runs."""
    Pages.ran.clear()
    for path in ("/large", "/large-stream"):
        found = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
        assert found["ok"] is False, found
    time.sleep(1.0)
    assert Pages.ran == []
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

    Pages.ticks.clear()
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
        Pages.opened.clear()
        assert operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], line)})["ok"] is True
        time.sleep(0.5)
        assert Pages.opened == [], (line, Pages.opened)
        assert not any("/opened" in url for url in _urls(user_home)), (line, _urls(user_home))
    assert _registrations(home, user_home) == "0"


def _nothing_leaked(*, loaded: bool = False) -> None:
    """After `LATE_SECONDS` and more: the late cross-site page's workers never ran and the service got nothing; the page
    itself never ran either, unless it was `loaded` under the checks by an operation (its own request only)."""
    time.sleep(LATE_SECONDS + 2.0)
    ran = [path for path in Pages.worker_ticks if not (loaded and path == "/worker-tick/leaky-ran")]
    assert ran == [], Pages.worker_ticks
    assert ServiceHandler.hits == [], ServiceHandler.hits


def test_a_navigation_started_by_the_bridges_own_read_of_the_page_never_commits_after_it_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at 2eb6f0d, defect 1, in real headless Chromium: a getter on `document.title` - which the
    bridge reads at the end of every operation (`PAGE_JS`) - sends the tab to a cross-site page that answers late. At
    2eb6f0d that navigation was let through, its response arrived after the bridge had let go, the page committed
    without `worker-src 'none'` and its workers read the owner's local service. Now the end of the operation fails it
    (or closes the tab): nothing of it runs."""
    port4, _ = service
    Pages.worker_ticks.clear()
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
    Pages.worker_ticks.clear()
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
    Pages.slow.clear()
    slow = json.dumps(real_chrome.replace("/start", f"/slow-redirect?svc={port4}"))
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    said = operate(home, user_home, "host.browser.evaluate", {"expression": KEEPALIVE_JS % slow, "snapshot": False})
    operate(home, user_home, "host.browser.evaluate", {"expression": PING_JS % slow, "snapshot": False})
    time.sleep(SLOW_SECONDS + 2.0)
    assert ServiceHandler.hits == [], (said["value"], Pages.slow)
    assert Pages.slow == [], said["value"]
    # the browser's own `ping` is failed at its request also without the page's refusals
    monkeypatch.setattr(hostchrome, "REFUSE_JS", "void 0", raising=False)
    operate(home, user_home, "host.browser.navigate", {"url": real_chrome, "snapshot": False})
    operate(home, user_home, "host.browser.evaluate", {"expression": PING_JS % slow, "snapshot": False})
    time.sleep(1.0)
    assert Pages.slow == []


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
    assert ServiceHandler.hits == [], outcome
    assert outcome in (('"refused"',) if refusals == "page" else ('"error"', "failed")), outcome


def test_a_document_from_this_computers_own_address_in_its_network_never_runs_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 2 of #1044 at aab3c99, defect 3, in real headless Chromium: `lan.test`, which the system resolves to a
    public address and the browser to this computer's own address in its network. At aab3c99 only a document from the
    loopback was failed at its response: this one was shown and its script ran. Now a document from another address
    space than `Public` while the system resolved only public addresses is failed at its response, the operation
    fails and the tab is closed: its script never runs."""
    lan = lan_address()
    if lan is None:
        pytest.skip("this computer has no address of its own in a private network")
    server = http.server.ThreadingHTTPServer((lan, 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Pages.lan.clear()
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
    assert (outcome, Pages.lan) == ("failed", ["/lan-page"])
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
    Pages.slow.clear()
    sandboxed = real_chrome.replace("/start", f"/sandboxed?svc={port4}")
    for _ in range(20):
        assert operate(home, user_home, "host.browser.navigate", {"url": sandboxed, "snapshot": False})["ok"] is True
    time.sleep(SLOW_SECONDS + 2.0)
    assert (ServiceHandler.hits, Pages.slow) == ([], [])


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
    Pages.slow.clear()
    opening = real_chrome.replace("/start", f"/opening?svc={port4}")
    page = operate(home, user_home, "host.browser.navigate", {"url": opening})
    operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], f'- button "{button}"')})
    time.sleep(SLOW_SECONDS + 2.0)
    assert (ServiceHandler.hits, Pages.slow) == ([], [])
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
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/late-requests")})
    assert page["title"] == "late requests"
    again = operate(home, user_home, "host.browser.snapshot", {})
    assert again["title"] == "late requests", again
    assert again["snapshot"] == page["snapshot"]
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(again["snapshot"], '- button "Keep"')})
    assert clicked["ok"] is True, clicked
    time.sleep(0.5)
    assert Pages.chosen == ["/act?what=keep"]


def test_a_page_through_a_proxy_opens_in_the_real_chrome(home: Home, user_home: Path, proxied_chrome: str) -> None:
    """Review 2 of #1044 at a349734, defect 4, in real headless Chromium behind a forward proxy: the browser reports the
    address space `Unknown` for a response through a proxy. At a349734 that counted as a mismatch for a name the system
    resolves to public addresses only: every public page failed. Now only the loopback and a local network count; the
    response's own address is the proxy's."""
    found = operate(home, user_home, "host.browser.navigate", {"url": proxied_chrome})
    assert (found["ok"], found["title"]) == (True, "Start"), found
    assert "public.test" in ProxyHandler.hosts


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
    Pages.chosen.clear()
    moving = FRAMES_JS % (json.dumps(first), json.dumps(then))
    assert operate(home, user_home, "host.browser.evaluate", {"expression": moving, "snapshot": False})["ok"] is True
    assert {"/act?what=image", "/act?what=fetch"} <= set(Pages.chosen), Pages.chosen
