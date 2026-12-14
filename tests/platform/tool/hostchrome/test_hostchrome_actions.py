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
from pathlib import Path
from typing import Any, cast

import pytest
from websockets.sync.client import connect

from agent_platform import hostchrome
from agent_platform.state import Home

from .support import NAMES, NO_PROXY, Json, Pages, operate, ref_of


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
OWNER_GAP = 0.75
"""The longest pause an owner's tab already open may make in asking its site every 50 ms while an operation runs. It
covers the delays a slow runner under coverage and extra load adds by itself - gaps of 0.52 to 0.63 s in a `navigate`
(Reviews 1 and 2 of #1171), where 0.3 was the next likely failure - and stays well below the pauses it guards against:
at 3ffb8b6 the open tab stood still about as long as the new one, about a second in a `type` and about 12 s in a
`navigate`. A bridge that sleeps through its waits or resolves names in place holds up the new tab (`OWNER_MARGIN`) and
the `navigate` (its bound below), not the open one: its gap stayed below 0.1 s in both simulations (#1177)."""


def _first_beat(user_home: Path, url: str, tag: str) -> float:
    """Open an owner's page that asks its site (`BEAT`) and wait for its first request (tagged `tag`): how long after
    it was asked for."""
    asked = _open_owner_tab(user_home, url)
    until = time.monotonic() + 10
    while True:
        beats = [at for found, at in list(Pages.beats) if found == tag]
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
        params: Json = {"target": ref_of(page["snapshot"], '- textbox "Alpha"'), "text": "x", "submit": True}
        op_type = "host.browser.type"
        patch.setattr(hostchrome, "SETTLE_SECONDS", OWNER_SETTLE)  # a stall far above `OWNER_MARGIN`
        delay = OWNER_OPEN  # inside the first settling wait, not before it
    else:
        params = {"url": base.replace("/start", "/names-of-slow-lookups"), "snapshot": False}
        op_type = "host.browser.navigate"
    Pages.beats.clear()  # also the beats of an earlier test's pages
    _first_beat(user_home, base.replace("/start", "/beat?open"), "open")
    baseline = _first_beat(user_home, base.replace("/start", "/beat?base"), "base")  # nothing paused
    opened: list[float] = []
    fresh = base.replace("/start", "/beat?new")
    later = threading.Timer(delay, lambda: opened.append(_open_owner_tab(user_home, fresh)))
    Pages.beats.clear()
    started = time.monotonic()
    later.start()
    answer = operate(home, user_home, op_type, params)
    ended = time.monotonic()
    later.join()
    time.sleep(0.5)
    beats = list(Pages.beats)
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
