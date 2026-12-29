"""`host.browser.*` of the laptop bridge (ADR-904 section 4, stage S4b; `agent_platform.hostchrome`) in a real Chromium,
headless and with windows on a display (`real_chrome`, `windowed_chrome` of `conftest.py`): navigate, click, type and
evaluate, the reopen of a page between operations, input the browser does not deliver, and the owner's tabs while the
bridge is busy. What the bridge's tab may reach and run is in `test_hostchrome_isolation.py`."""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from websockets.sync.client import connect

from agent_platform import hostchrome
from agent_platform.state import Home

from .support import NAMES, NO_PROXY, SLOW_NAMES, Json, Pages, operate, ref_of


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
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(typed["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["error"], clicked["title"]) == (False, hostchrome.REOPENED, "Start")
    assert '[value="old"]' in clicked["snapshot"]
    # the page as the session saw it last: the click goes on
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(clicked["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["title"]) == (True, "Clicked old")
    name = ref_of(clicked["snapshot"], '- textbox "Name"')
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


def test_a_ref_of_a_page_that_reads_otherwise_after_its_reopen_is_never_clicked_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 10 of #1044 at 1c9bab3, defect J, in real headless Chromium: a list whose order changes between
    loads. At 1c9bab3 the ref of "Keep" from the last snapshot was clicked on the reopened page and hit "Delete" with
    `ok: true`. Now the click after the reopen is refused (the page does not read as the session saw it) and its
    answer carries the reopened page; a click on a ref of that snapshot hits the right element."""
    Pages.orders.clear()
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/order")})
    refused = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Keep"')})
    assert (refused["ok"], refused["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert Pages.chosen == []
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(refused["snapshot"], '- button "Keep"')})
    assert clicked["ok"] is True
    time.sleep(0.5)
    assert Pages.chosen == ["/chosen?keep"]


def test_a_form_whose_typed_text_is_gone_with_the_reopen_is_never_sent_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 10 of #1044 at 1c9bab3, defect J, in real headless Chromium: a transfer form prefilled with 1000;
    the session typed 10, then clicked "Transfer" in the next operation. At 1c9bab3 the reopen had reset the field and
    the site received `amount=1000` with `ok: true`. Now the click is refused and nothing reaches the site."""
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/transfer")})
    typed = operate(
        home, user_home, "host.browser.type", {"target": ref_of(page["snapshot"], '- textbox "Amount"'), "text": "10"}
    )
    assert '[value="10"]' in typed["snapshot"]
    sent = operate(home, user_home, "host.browser.click", {"target": ref_of(typed["snapshot"], '- button "Transfer"')})
    assert (sent["ok"], sent["error"]) == (False, hostchrome.REOPENED)
    assert '[value="1000"]' in sent["snapshot"]
    time.sleep(0.5)
    assert Pages.chosen == []


def test_two_links_that_read_alike_are_never_mixed_up_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K, in real headless Chromium: two links both named "Open", to
    `/act?what=view` and `/act?what=delete`, that swap places on every load - the snapshot reads the same. The session
    reads their addresses with `evaluate` and clicks the ref of "view" in the next operation. At 9017e52 the identical
    snapshot let the click through and it opened "delete". Now the element behind the ref has another fingerprint
    (its `href`, its place): the click is refused - it opens the one the session read, or nothing, never the other."""
    Pages.loads.clear()
    Pages.chosen.clear()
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
    assert "/act?what=delete" not in Pages.chosen, Pages.chosen


def test_two_icon_buttons_with_swapped_actions_are_never_mixed_up_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K: two icon-only buttons (no name: `- button ""` each) whose actions
    swap places on every load. At 9017e52 the click on the ref of the first one ran the other's action. Now the
    fingerprint (the button's `onclick` and its icon's `src`) differs: refused, no action runs."""
    Pages.loads.clear()
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/icons")})
    assert page["snapshot"].count('- button ""') == 2
    clicked = operate(home, user_home, "host.browser.click", {"target": "e1"})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert Pages.chosen == []


def test_a_selector_to_an_element_outside_the_snapshot_is_refused_after_a_reopen_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 11 of #1044 at 9017e52, defect K: a CSS selector that names an element the snapshot holds no ref
    of (a `div` with a handler). At 9017e52 the click after the reopen went through and ran its handler. Now a
    selector after a reopen acts only on an element whose fingerprint the session saw: refused."""
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/secret")})
    assert '- button "Go"' in page["snapshot"]
    clicked = operate(home, user_home, "host.browser.click", {"target": "#secret"})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert Pages.chosen == []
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
    Pages.loads.clear()
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
    assert page["snapshot"].count('- button "Remove"') == 2
    for _ in range(3):
        clicked = operate(home, user_home, "host.browser.click", {"target": "e1"})
        assert (clicked["ok"], clicked["error"]) == (False, hostchrome.REOPENED)
    time.sleep(0.5)
    assert Pages.chosen == []


def test_a_layer_over_the_target_takes_no_click_of_the_bridge_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str
) -> None:
    """Review 1 pass 12 of #1044 at 7933110, in real headless Chromium: a transparent layer over the whole page takes
    every click. At 7933110 the click on the ref of "Go" reached the layer's handler. Now the bridge looks, in its own
    world, which element is at the click's point: another one refuses the click (`COVERED`)."""
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", "/overlay")})
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Go"')})
    assert (clicked["ok"], clicked["error"]) == (False, hostchrome.COVERED)
    time.sleep(0.5)
    assert Pages.chosen == []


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
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": real_chrome.replace("/start", path)})
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Keep"')})
    time.sleep(0.8)
    if clicked["ok"] is False:
        assert clicked["error"] in (hostchrome.COVERED, hostchrome.MOVING, hostchrome.REOPENED), clicked
        assert Pages.chosen == []
    else:
        assert Pages.chosen == ["/act?what=keep"]


def test_a_click_and_an_enter_reach_the_page_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P, in a windowed Chromium on a virtual display: at 8dea77d the
    bridge's tab was a background tab of the window that shows another tab, and the browser delivered no input to it -
    a click answered `ok` and the site got nothing, a typed text with `submit` arrived but its form was never sent. Now
    the tab is a window of its own, not brought to the front: the click and the Enter reach the page."""
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/windowed")})
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Keep"')})
    time.sleep(0.5)
    assert (clicked["ok"], Pages.chosen) == (True, ["/act?what=keep"]), clicked
    query = ref_of(clicked["snapshot"], '- textbox "Query"')
    typed = operate(home, user_home, "host.browser.type", {"target": query, "text": "hello", "submit": True})
    time.sleep(0.5)
    assert (typed["ok"], Pages.chosen) == (True, ["/act?what=keep", "/sent?q=hello"]), typed


def test_input_the_browser_does_not_deliver_is_never_answered_ok_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 17 of #1044 at 8dea77d, defect P: where the browser delivers no input to the bridge's tab (here
    forced as at 8dea77d: a background tab of the window that shows another tab, without the focus emulation that
    shows it), a click and a typed `submit` are refused - `UNDELIVERED`, `UNREACHED` -, never answered `ok`, and
    nothing reaches the site."""
    monkeypatch.setattr(hostchrome, "NEW_TAB", {"url": hostchrome.BLANK, "background": True}, raising=False)
    monkeypatch.setattr(hostchrome, "SHOWN", {"enabled": False}, raising=False)
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/windowed")})
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Keep"')})
    assert (clicked["ok"], clicked.get("error")) == (False, getattr(hostchrome, "UNDELIVERED", "undelivered")), clicked
    query = ref_of(clicked["snapshot"], '- textbox "Query"')
    typed = operate(home, user_home, "host.browser.type", {"target": query, "text": "hello", "submit": True})
    assert (typed["ok"], typed.get("error")) == (False, getattr(hostchrome, "UNREACHED", "unreached")), typed
    time.sleep(0.5)
    assert Pages.chosen == []


@pytest.mark.parametrize("field", ["Story", "Note"])
def test_an_enter_that_adds_a_line_is_ok_in_a_windowed_chrome(
    home: Home, user_home: Path, windowed_chrome: str, field: str
) -> None:
    """Review 1 pass 18 of #1044 at 07e8a55, defect Q, in a windowed Chromium: an Enter in a `<textarea>` (`Story`) or a
    contenteditable element (`Note`) of a form with a submit button adds a line - the browser sends no form. At 07e8a55
    the bridge took every form with a submit button for one an Enter sends, and answered the delivered Enter `ok:
    false` (`the Enter did not reach the page or the form was not sent`). Now only a text-like `<input>` sends its form
    by an Enter: the Enter arrived (the page counts its input), the answer is `ok`, nothing was sent."""
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": windowed_chrome.replace("/start", "/editors")})
    typing = {"target": ref_of(page["snapshot"], f'- textbox "{field}"'), "text": "hello", "submit": True}
    typed = operate(home, user_home, "host.browser.type", typing)
    assert (typed["ok"], typed.get("error"), typed["title"]) == (True, None, f"{field} 6"), typed
    time.sleep(0.5)
    assert Pages.chosen == []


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


def test_the_pages_assignments_in_strict_mode_work_and_the_refusals_hold_in_the_real_chrome(
    home: Home, user_home: Path, real_chrome: str, service: tuple[int, int]
) -> None:
    """Review 2 of #1044 at a349734, defect 5, in real headless Chromium: at a349734 the replacements of `REFUSE_JS`
    were read-only, so a page that assigns its own `fetch`, `WebSocket`, `sendBeacon` or `open` in strict mode threw.
    Now they are writable (and still not configurable): the assignments work, and a request kept alive through the
    page's own `fetch` - which can only call the bridge's - is refused all the same."""
    port4, _ = service
    Pages.slow.clear()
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
    assert Pages.slow == []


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
    Pages.chosen.clear()
    page = operate(home, user_home, "host.browser.navigate", {"url": url})
    typing = {"target": ref_of(page["snapshot"], f'- textbox "{field}"'), "text": text, "submit": True}
    typed = operate(home, user_home, "host.browser.type", typing)
    time.sleep(0.5)
    if sent is None:
        assert (typed["ok"], typed.get("error"), Pages.chosen) == (False, hostchrome.UNSUBMITTED, []), typed
    else:
        assert (typed["ok"], typed.get("error"), Pages.chosen) == (True, None, sent), typed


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
    clicked = operate(home, user_home, "host.browser.click", {"target": ref_of(page["snapshot"], '- button "Big"')})
    time.sleep(1.0)
    assert clicked["ok"] is True, clicked
    assert clicked["title"] == "refused,refused,refused", clicked
    assert _window_state(user_home, target) == "normal"


OWNER_PATIENCE = 20.0
"""How long the test below keeps the bridge busy for the owner's tabs at most: far more than a page needs on a slow
machine, so only a bridge that holds them up gets there - and the test fails."""
OWNER_BEATS = 3
"""How often the owner's tab already open asks its site while the bridge is busy before the bridge may go on: more than
the requests that were on their way when it became busy."""
SETTLING_WAITS = 2
"""The settling waits of a `type` with `submit` (`Operation.type`): after the Enter, and before the page is read."""


def _within_patience(condition: Callable[[], bool]) -> bool:
    """Whether `condition` came true, waited for at most `OWNER_PATIENCE`."""
    until = time.monotonic() + OWNER_PATIENCE
    while not condition():
        if time.monotonic() > until:
            return False
        time.sleep(0.005)
    return True


def _open_owner_tab(user_home: Path, url: str) -> None:
    """Open a page of the owner's in the real Chromium at `url`, in a window of its own so it stays shown (a hidden
    tab's timers are slowed by the browser itself), through a connection of its own to the browser's endpoint as
    another program of the owner's would."""
    port, path = (user_home / hostchrome.ACTIVE_PORT).read_text().split("\n")[:2]
    with connect(f"ws://127.0.0.1:{port}{path}", origin=None, **NO_PROXY) as owner:
        made = {"id": 1, "method": "Target.createTarget", "params": {"url": url, "newWindow": True}}
        owner.send(json.dumps(made))
        assert "targetId" in json.loads(owner.recv(timeout=5.0))["result"]


class OwnerAtWork:
    """The owner while the bridge is busy: `begin` opens a new tab at `url` (tagged `new`) in a thread of its own, once;
    `went_on` is set when that tab asked its site and the one already open (tagged `open`) asked its own `OWNER_BEATS`
    times, both since `begin`."""

    def __init__(self, user_home: Path, url: str) -> None:
        self.went_on = threading.Event()
        self.before = 0
        self.calls = itertools.count()
        self.thread = threading.Thread(target=self._work, args=(user_home, url), daemon=True)

    def begin(self) -> None:
        if next(self.calls) == 0:
            self.before = len(Pages.beats)
            self.thread.start()

    def _work(self, user_home: Path, url: str) -> None:
        _open_owner_tab(user_home, url)
        if _within_patience(self._asked):
            self.went_on.set()

    def _asked(self) -> bool:
        tags = [tag for tag, _at in Pages.beats[self.before :]]
        return "new" in tags and tags.count("open") >= OWNER_BEATS


def _busy_settling(patch: pytest.MonkeyPatch, owner: OwnerAtWork) -> list[float]:
    """The first settling wait of a `type` goes on, as the bridge itself waits, until the owner's tabs went on. The
    answer collects every settling wait that goes through `Browser.wait`, the wait that keeps reading."""
    waiting = hostchrome.Browser.wait
    settled: list[float] = []

    def settle(browser: hostchrome.Browser, seconds: float) -> None:
        if seconds == hostchrome.SETTLE_SECONDS:
            settled.append(seconds)
        if seconds == hostchrome.SETTLE_SECONDS and not owner.went_on.is_set():
            owner.begin()
            until = time.monotonic() + OWNER_PATIENCE
            while not owner.went_on.is_set() and time.monotonic() < until:
                waiting(browser, seconds)
            assert owner.went_on.is_set(), "the owner's tabs stood still while the bridge settled"
        waiting(browser, seconds)

    patch.setattr(hostchrome.Browser, "wait", settle)
    return settled


def _busy_first_own_lookup(patch: pytest.MonkeyPatch, owner: OwnerAtWork) -> None:
    """This computer's own addresses never found yet, and their lookup ends only once the owner's tabs went on (Review
    1 pass 21 of #1044 at 0cb6abb)."""
    finding = hostchrome._find_own

    def slowly() -> None:
        owner.begin()
        assert owner.went_on.wait(OWNER_PATIENCE), "the owner's tabs stood still during the lookup"
        finding()

    patch.setattr(hostchrome, "_find_own", slowly)
    patch.setattr(hostchrome, "OWN_FIRST_SECONDS", 2 * OWNER_PATIENCE)
    patch.setitem(hostchrome._own, "at", -hostchrome.OWN_SECONDS)
    patch.setitem(hostchrome._own, "asking", None)


@pytest.mark.parametrize("kind", ["real_chrome", "windowed_chrome"])
@pytest.mark.parametrize("action", ["type", "navigate", "first own lookup"])
def test_the_owners_tabs_run_on_while_the_bridge_is_busy_in_the_real_chrome(
    home: Home, user_home: Path, request: pytest.FixtureRequest, kind: str, action: str
) -> None:
    """Review 2 of #1044 at 3ffb8b6, defect 1, in a headless and a windowed Chromium: while an operation runs, every new
    page of the browser and every request of the browser passes the bridge first; the owner's go on only when the
    bridge reads the browser's messages. At 3ffb8b6 the bridge did not read while it slept (a click's or a typed
    Enter's settling) or while the system resolved a name of its tab's requests: an owner's tab opened into a `type`
    with `submit` stood still for about a second, one opened during a `navigate` to a page with images of four names
    whose lookups take 3 s each for about 12 s, and a tab already open paused as long. Now the bridge keeps reading
    while it waits and resolves names in threads of its own, at most `RESOLVE_SECONDS` each (a name not resolved by then
    fails its request). Review 1 pass 21 at 0cb6abb: the first lookup of this computer's own addresses (`first own
    lookup`, reached when the four names resolve to a public address at once) ran in place while the requests were
    paused; now the operation finds them before it pauses anything.

    The order of the events shows it, no time: the bridge becomes busy - in the first settling wait, in the lookups of
    the names, in that first lookup - and stays so until the owner's new tab, opened meanwhile, asked its site and the
    open one went on asking its own (`OwnerAtWork`). A bridge that holds them up stays busy until `OWNER_PATIENCE` and
    fails. The `navigate` gives up all four lookups while they still run, never waiting for one. A `type` with `submit`
    settles twice, and the owner's tabs go on during one wait: both must go through `Browser.wait`, so a plain sleep in
    place of either one fails (`SETTLING_WAITS`)."""
    base = str(request.getfixturevalue(kind))
    patch = cast(pytest.MonkeyPatch, request.getfixturevalue("monkeypatch"))
    owner = OwnerAtWork(user_home, base.replace("/start", "/beat?new"))
    answered = threading.Event()
    begun: set[str] = set()
    ended: list[str] = []
    settled: list[float] = []

    def slow(host: str) -> list[str]:
        if host.startswith("slow") and action == "first own lookup":
            return ["203.0.113.40"]
        if host.startswith("slow"):
            begun.add(host)
            owner.begin()
            answered.wait(OWNER_PATIENCE)
            ended.append(host)
        return list(NAMES.get(host, []))

    def give_up() -> None:
        """The time of the lookups is over once the owner's tabs went on and all four of them run."""
        if _within_patience(lambda: owner.went_on.is_set() and len(begun) == SLOW_NAMES):
            patch.setattr(hostchrome, "RESOLVE_SECONDS", 0.0)

    patch.setattr(hostchrome, "resolve", slow)
    if action == "type":
        page = operate(home, user_home, "host.browser.navigate", {"url": base.replace("/start", "/handled")})
        params: Json = {"target": ref_of(page["snapshot"], '- textbox "Alpha"'), "text": "x", "submit": True}
        op_type = "host.browser.type"
    else:
        params = {"url": base.replace("/start", "/names-of-slow-lookups"), "snapshot": False}
        op_type = "host.browser.navigate"
    Pages.beats.clear()  # also the beats of an earlier test's pages
    _open_owner_tab(user_home, base.replace("/start", "/beat?open"))
    assert _within_patience(lambda: "open" in [tag for tag, _at in list(Pages.beats)]), "the open tab asks its site"
    if action == "type":
        settled = _busy_settling(patch, owner)
    elif action == "first own lookup":
        _busy_first_own_lookup(patch, owner)
    else:
        patch.setattr(hostchrome, "RESOLVE_SECONDS", 2 * OWNER_PATIENCE)
        threading.Thread(target=give_up, daemon=True).start()
    try:
        answer = operate(home, user_home, op_type, params)
        still_running = (len(begun), list(ended))
    finally:
        answered.set()
    assert answer["ok"] is True, answer
    assert owner.went_on.is_set(), "the operation ended before the owner's tabs went on"
    if action == "type":
        assert len(settled) == SETTLING_WAITS, "a settling wait did not keep reading the browser's messages"
    if action == "navigate":
        assert still_running == (SLOW_NAMES, [])  # never the four lookups one by one
