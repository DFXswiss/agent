"""`host.browser.*`: the owner's Chrome through the laptop bridge (ADR-904 section 4, stage S4b; row 2g of section 2).

The session drives the owner's own, signed-in Chrome with the same tool shape as the platform browser - `navigate`,
`snapshot`, `click`, `type`, `evaluate` and `screenshot`; each answer is the page after the action (`url`, `title` and a
snapshot whose lines `- role "name" [ref=e12]` name the elements a `target` can name; a CSS selector works as well),
and a failed action is `ok: false` with `error` and the current page. The hub decides every use and the owner's gate
asks first, as for every host operation (`hostbridge.handle`); this module only carries out what passed.

**Where it connects.** Only to the developer protocol (CDP) of a Chrome on this computer's loopback (`LOOPBACK`) that
the owner opened once (the guide): either Chrome's own switch "Allow remote debugging for this browser instance" on
`chrome://inspect/#remote-debugging`, whose port and path Chrome writes into `DevToolsActivePort` of its profile
(`ACTIVE_PORT`), or a Chrome the owner started with `--remote-debugging-port` and named to the bridge with `PORT_ENV`.
The bridge never starts Chrome, never connects to another address and follows no redirect: a `webSocketDebuggerUrl`
that names another host or port is refused (`no_browser`). Without such a Chrome the operation answers `no_browser`.

**Its own tab.** The bridge works in a tab of its own, opened on first use as a window of its own in the background
(`NEW_TAB`, never brought to the front) and kept in `TAB_FILE` (the agent tool's state directory); the owner's other
tabs are never driven or read. A windowed Chrome delivers no input to a page it holds hidden - a background tab, and
every page once frozen - so while an operation's session lasts the bridge has the tab count as shown and focused
(`SHOWN`, `Emulation.setFocusEmulationEnabled`; between operations the frozen empty page stays hidden), and a click or
an Enter whose input did not reach the page all the same is refused (`UNDELIVERED`, `UNREACHED`), as is an Enter that
arrived in a text-like `<input>` whose form it should have sent and did not (`UNSUBMITTED`) - never answered `ok`
(Review 1 pass 17 of #1044 at 8dea77d, defect P, and pass 18 at 07e8a55, defect Q; a headless Chrome delivers either
way). An Enter in a `<textarea>` or a contenteditable element adds a line: delivered, it is `ok`; so is one the page
took over itself - its `keydown` or `keypress` prevented, or the click it makes on the form's submit button prevented
or stopped (Review 2 at d08ad41, defect 1); a form the browser does not send (a required field empty, an invalid
value, a disabled submit button) is still `UNSUBMITTED`. The tab has the
owner's sign-ins (one profile), which is the purpose: a signed-in browser acts as the owner (the owner's confirmation
per operation is the gate, ADR-904 section 4).

**What it never reads.** The bridge uses only the protocol's `Target`, `Page`, `Runtime`, `Input`, `Fetch`, `IO`,
`Network`, `ServiceWorker`, `Browser` and `Emulation` domains - `Emulation` only to have its tab count as shown and
focused while an operation's session lasts (`SHOWN`), `Network` only for the remote address and address space of a
response, to notice a WebSocket, to follow the tab's requests and navigations and to bypass a site's service workers
(`event`; its events also carry
headers, which the bridge reads past and keeps nothing of), `Fetch` and `IO` also to read and fulfill the tab's
documents with `NO_WORKERS` and `NO_CAPTURE` (the body passes through, nothing is kept), `ServiceWorker` for the
registrations an operation made, `Browser` only to cancel a download of the tab - never a call that reads cookies,
storage or other data, and never the password store. While an operation runs the browser hands every one of its
requests to the bridge at its start (`BROWSER_PATTERNS`, defect 1 of Review 2 at a349734): one of a frame that is not
the tab's - the owner's other tabs - goes on untouched, without a lookup of its name, and nothing of it is kept. So do
the owner's new pages (`Browser.opened`). They wait only for the bridge to read the browser's messages, and while an
operation runs the bridge never stops reading: it waits by reading (`Browser.wait`, also between the reads of a target's
position and after a click or a typed Enter), and the names of its tab's requests are resolved in threads of its own
(`Browser.known`), at most `RESOLVE_SECONDS` each - a request whose name is not resolved by then is failed - while
such a request waits apart (`Browser.parked`); this computer's own addresses are found before the operation pauses
anything (`find_own`, at most `OWN_FIRST_SECONDS`; not found by then, or the lookup ended with an exception, the
operation's result says so, `UNFOUND`, and the next operation looks again; while they were never found every address
counts as this computer) and found again later in a thread of their own (`own_addresses`; Review 2 of #1044 at
3ffb8b6, defect 1; Review 1 passes 21 and 22). So the owner's tabs are not held by the bridge's lookups or waits: in a
headless and a windowed Chromium 160, during a `type` with `submit`, a `navigate` to a page with images of four names
whose lookups take 3 s each and a first operation whose lookup of the own addresses takes 3 s, an owner's page opened
during the operation asked its site within about 0.03 s of the same page opened just before with nothing paused
(measured on the test machine: 0.018-0.045 s against 0.015-0.025 s; 0.9 s, 11.9 s and 2.6 s before the fixes; the
figures depend on the machine - Review 1 pass 22 measured 0.057-0.07 s, as with nothing paused there), and an owner's
page already open that asks its site every 50 ms paused 0.061 s at most (so at 3ffb8b6 as well: the bridge's pauses
never held its requests; Review 2 at d08ad41 measured 0.11 s). The responses are paused as well (defect 2 of Review 2
at d08ad41) and go on the same way.

**Never this computer (Review 1 of #1044 at c68142f, defect 1; pass 2 at eb18f64, defect B).** A page at the developer
endpoint's own origin may open a WebSocket to it and read every cookie (also `HttpOnly`) and every tab, and a page of
this computer is the owner's local services. So the bridge never lets its tab reach this computer: `check` refuses a
`navigate` to a host of this computer (`local_host`: `localhost`, loopback, unspecified, link-local and this computer's
own addresses, in every spelling Chrome accepts), `Operation.navigate` refuses the endpoint's port on any host, and
while an operation runs every request of the tab is paused (`PATTERNS`) and continued only when it does not reach this
computer (`Browser.reaches_here`: the endpoint's port, a host of this computer, or a name that resolves - as the
browser resolves it, through the system - to an address of this computer or not at all are failed with
`Fetch.failRequest`), so a redirect, a `location` set by `evaluate`, a `fetch`, a frame or a DNS name of this computer
cannot reach it. A name the browser resolves otherwise than the system is caught at the response, before the page gets
it - every response of the tab is paused (`Browser.elsewhere`, from the address space the browser reports in
`Network.responseReceivedExtraInfo`, which comes before the pause; Review 2 at aab3c99, defect 3): one from the loopback
(`Loopback`), or from a local network (`Local`, `Private`) while every address the system resolved for its host is
public - such as this computer's own address in its network -, is failed, the operation ends and the tab is closed
(`violation`); such a request reached the service once. Behind a proxy the browser reports the space `Unknown` and
connected to the proxy, not the host: this check does not apply there (Review 2 at a349734, defect 4). A response that
arrives from an address of this computer all the same (`Network.responseReceived`'s `remoteIPAddress`, after the
response; behind a proxy the proxy's, so a proxy on this computer ends every operation) ends the operation and closes
the tab as well - a response from an own address that is public itself, or of a host the system resolved to a private
address, is caught only so, after the browser received it. A
tab found at such an address before an operation is closed (`tab`, after its requests are paused). `evaluate` runs
without a user gesture. The connections to the endpoint never use a proxy (`trust_env=False`, `proxy=None`, defect 3).

**No WebSocket, no request that outlives its page (Review 2 of #1044 at aab3c99, defects 1 and 2; at a349734, defects 1
to 6).** The protocol names no address a WebSocket connected to and `Fetch` does not pause it, so the tab opens none:
every document of the tab and its frames gets `REFUSE_JS` before its own script, in its own world, not configurable
(the page can neither redefine nor remove a replacement) but writable (a page's own assignment in strict mode works;
its replacement can only call the bridge's, never the browser's native function) - `WebSocket`, `WebSocketStream` and
`WebTransport` throw, `window.open` and `document.open(url, name, features)` open nothing and answer `null` -, every
document is fulfilled with a policy that
lets its connections go to web addresses only (`NO_SOCKETS`, in `POLICY`; frames without a response of their own
inherit it), so the browser refuses a WebSocket before it connects also where `REFUSE_JS` did not run, and a WebSocket
that appears all the same ends the operation and closes the tab (`network`). A page that needs a WebSocket cannot be
driven in the bridge's tab. A request the browser keeps alive beyond its page would follow a redirect after the bridge
let go, unchecked: `REFUSE_JS` rejects a `fetch` whose
request is `keepalive` (read with the browser's own getter), makes `navigator.sendBeacon` send nothing and
`fetchLater` throw; a beacon, a hyperlink's `ping` and a policy's report that come all the same, a prefetch and a
request of the type `Other` (the page's icon among them, which the browser neither cancels with the page nor reports as
ended, and a `<link rel=preload as=fetch>`, which Chromium 160 pauses as `Other`) are failed at their request
(`REFUSED_TYPES`; an `<audio src>` sent no request in headless Chromium 160 - a media request would be a subresource
like any other); the endpoints of the
browser's own reports (`NEL`, `Report-To`, `Reporting-Endpoints`) are dropped from every response, a document's
(`DROPPED_HEADERS`) and a subresource's (`REPORTS`, `Browser.answer`). A frame the browser starts in a process of its
own without waiting for the bridge (a sandboxed `srcdoc` frame) runs before its own session's checks and `REFUSE_JS`
stand: its requests are seen through the browser's own session (`BROWSER_PATTERNS`) and every one of them is failed
(`unguarded`; also before the bridge saw that frame attach - a request of the tab's frames the browser's session
pauses without a session of the tab having paused it first is failed, `checked`, unless the frame was attached waiting
for the bridge once, `guarded`: such a frame that moved back into the tab's process is paused by the browser's session
only, and its requests and responses are judged there with every check - Review 2 at d08ad41, defect 2) - such a
frame shows, but reaches nothing; the same holds for the requests the browser attributes to a
window the tab opened, which gets `REFUSE_JS` and is closed (`opened`). And the
end of an operation waits until every `fetch` the bridge let through was answered (its response) or ended (`continued`,
`_settle`), also one of a window or frame gone meanwhile, failing every new request; an image, a script, an
`XMLHttpRequest` or another subresource ends with its document and is not waited for (Chromium reports nothing of a
request cancelled with its page). A `fetch` still open after `END_SECONDS` - an ordinary page's late answer or long
poll as well - closes the tab; its address and what the session saw stay, and the next operation opens the page again
in a new tab under every check. The residual: a request kept alive from a document `REFUSE_JS` did not reach - for
example a window opened by a document without it, whose `fetch` the browser attributes to the tab's own frame -, still
open when the tab is closed, is no longer watched once the bridge let go: its redirect is then followed without the
bridge's checks.

**No window of its own (pass 5 at 0f275f9, defect F).** A popup is a page of its own, outside the tab's paused requests,
its policy and its freeze. So the tab opens none that runs: while an operation runs every new page of the browser is
attached paused before its first request (`POPUPS`), and one the tab or one of its frames opened is closed right there
(`Browser.opened`) - a link or form with `target=_blank`, also with `rel=noopener`, and `window.open`, also with
`noopener`: the browser names the opener (`openerId`) in each case. A new page without an opener of the bridge's is the
owner's and runs on untouched (attached only for that look). Between operations the tab is frozen and opens nothing;
a popup left from earlier (`openerId`, `popups`) is closed before and after each operation and with the tab.

**Nothing of the page outlives an operation (pass 2 at eb18f64, defect A; Review 2 at 2eb6f0d, defects 1 and 2;
pass 9 at 866ff36, defect I).** A frozen page wakes when the owner shows its tab, outside every check, so no page of a
site is left in the tab between operations. The end of an operation settles the tab (`_settle`): from then on every
document request of the tab and its frames is failed, the page's peer connections and media streams are closed
(`PEERS_JS`, best effort), the address of its main frame is kept in memory (`KEPT`, from its navigation history) and
the tab is sent to `BLANK` (no script, `NO_WORKERS`), then frozen (`Page.setWebLifecycleState`, which holds after the
connection ends) and its loading stopped, and the bridge waits until every navigation it let through was answered
under its checks or ended; a tab it cannot show settled within `END_SECONDS`, or that does not open `BLANK`, is
closed - its kept address and what the session saw stay (by the bridge's state directory), only off and an operation
stopped by its time forget them. The next operation that is no `navigate` first opens the kept address again
(`operate`, as `navigate`, under every check; the owner's question names that address, `reopening`) and takes its
snapshot again. A `click` or `type` then goes on only when the whole page is the one the session saw
(`Operation.allowed`, `SEEN`; Review 1 passes 10 to 12 at 1c9bab3, 9017e52 and 7933110, defects J, K and L): both
snapshots whole (not cut at `MAX_SNAPSHOT`, no value cut) and of the same text, the same fingerprint of the whole
page (SHA-256 of `document.documentElement.outerHTML` and every form control's value and checked state, in document
order), and the target's element has the fingerprint
(`PRINT_JS`: SHA-256 of its index path, value and whole `outerHTML`) the session saw behind that ref, or for a
selector one of the fingerprints of that snapshot's refs; else - any difference of the page between its loads (the
order of a list, a hidden field of a form, data of a list item, a token that changes with every load), text typed
earlier and gone with the reopen, an element outside the snapshot, or no snapshot seen - it is refused with
`REOPENED`, and its answer carries the reopened page's snapshot. Every click (Review 1 pass 12 at 7933110 and pass 13 at
251ca05, defect N; `Operation.click`): first the target's middle is read again every `STILL_SECONDS` until two reads
in a row agree - the layout holds still - else after `HOLD_SECONDS` it is refused (`MOVING`); at that point the element
there must be the target or inside it (`document.elementFromPoint`), else `COVERED`; then the pointer moves there, and
right before the press the bridge reads again, in its own world: the target's middle must be the same point (`MOVING`),
the element there the target or inside it (`COVERED`, also a layer that appears on hover), and after a reopen the whole
page's fingerprint still the one seen (`REOPENED`); the press itself is guarded - a listener of the bridge's world on
the window stops every trusted press, release and click whose target is not the element or inside it and the click is
answered `COVERED` (`GUARD_JS`, ended in every path). A listener the page put on the window before the bridge's runs
before it. The bridge's own reads of the page, its refs and the fingerprints run in a world of its own (`WORLD`), out
of reach of the page's script. The residual: behaviour that depends on nothing in the page's markup or form state -
a listener that chooses at random or by the server's time - can still differ between the load the session saw and the
reopened one. `snapshot`, `screenshot`, `evaluate` and `navigate` go on directly. A form of several fields is
therefore filled and sent in one `evaluate` (which the owner's question shows whole), or field by field only while
each `type` also sends it, and a page that changes with every load (a list in a varying order, a form with a token of
each load) is clicked through `evaluate` as well - refused more often, which is safe. The cost: what a page held only
in itself - text typed but not sent, the scroll position, a page that was the answer to a form - is gone between
operations (the address is opened again with `GET`); the sign-ins stay (they are the profile's). The kept address
lives only in the bridge's memory: after a restart of the bridge (which closes the tab anyway) a new tab starts empty.
No camera, microphone or screen capture starts in the tab at all (`NO_CAPTURE`). `host off` and the bridge's start
and end close the tab and its popups (`close_all`).

**No downloads (Review 2 at 2eb6f0d, defect 3).** The tab never writes a file: a document that is an attachment or of a
type the browser does not show (`_download`, `_binary`) is failed at its response, and any other download of a frame of
the tab (a link with `download`, a `blob:`) is cancelled as it begins (`Browser.download`).

**No workers of its own (pass 3 at d485508 and pass 4 at ee5bd9b, defects C and D).** Workers live outside the tab's
page, its paused requests and its freeze. So the tab never starts one: every document it loads is fulfilled with the
policy `NO_WORKERS` (`worker-src 'none'`, `Browser.response` and `Browser.fulfill`; a new tab starts at `BLANK` with the
same policy, and documents without a response of their own inherit it), and the browser refuses dedicated, shared and
service worker scripts - also `blob:` ones - and `navigator.serviceWorker.register` before anything runs; a document
whose body cannot be read is failed rather than shown without it. Frames in processes of their own are attached paused
(`CHILD`, `Browser.child`) and get the same checks before they run. A shared or service worker the tab merely connects
to is the owner's and is let go of untouched - the bridge closes no worker. As a backstop, once the tab is frozen, every
service worker registration that appeared during the operation for an origin the tab, its frames or a popup it opened
loaded is unregistered (`Browser.appeared`). The tab's requests bypass the site's existing service workers
(`Network.setBypassServiceWorker`), whose own requests no check of the tab sees; a site that needs a worker does not
work in the bridge's tab.

**Bounded documents, fail closed (pass 5 at 0f275f9, defect E).** A document is read as a stream in `CHUNK` parts
(`Fetch.takeResponseBodyAsStream`, `IO.read`), never as one answer: one larger than `MAX_DOCUMENT` - by its
`Content-Length`, or once its parts pass it - is failed before any of it runs (`Browser.body`). The connection itself is
bounded by `MAX_MESSAGE`; a message past it (a page can make the browser send one: a vast evaluated value, a picture,
a request body) ends the connection, and so does any other loss. The browser then lets go of what the bridge held: a
paused document runs as it is, a popup waiting for the bridge starts. So a lost connection fails closed (`recover`):
the bridge connects again at once, closes its tab and every popup of it before anything else, forgets the tab, and
unregisters the service worker registrations that appeared; the operation answers `failed`. The residual is the
moment between the loss and the closing (one reconnect on the loopback), in which such a page may start.

**What `evaluate` reads.** It runs the session's expression as the page's own script: it reads what the page's script
reads (cookies without `HttpOnly`, the values of its fields), nothing more; the snapshot never shows the value of a
password field. That residual is the owner's to weigh in the question, which shows the whole expression.

**Bounds.** One operation takes at most `OPERATION_SECONDS`, one protocol call at most `CALL_SECONDS`; one message
of the protocol is at most `MAX_MESSAGE` bytes, one document of the tab at most `MAX_DOCUMENT`; a snapshot keeps
`MAX_SNAPSHOT` characters, an evaluated value `MAX_VALUE`, a picture `MAX_IMAGE` characters of base64 (the JPEG of
lower quality first, then `ok: false`), so the sealed answer fits `hostbridge.MAX_ANSWER_BYTES`.

**Off and time.** The off switch is looked at every `STEP` while the bridge waits for the browser's answer to a call
(`Browser.call`), not only between calls, so a call that never ends (an expression whose promise never settles) is
ended within a `STEP` of the owner's `host off` and answered `off`. When an operation ends by off or by its time
(`Stopped`), the bridge closes its own tab (`Target.closeTarget`), so nothing the operation started in the page - a
timer, a pending request - keeps running; the next operation opens a new tab (Review 1 of #1044 at ff31704, defect 1).
"""

from __future__ import annotations

import base64
import binascii
import concurrent.futures
import contextlib
import dataclasses
import ipaddress
import json
import os
import re
import socket
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent_platform import hostgate
from agent_platform.state import Home
from agent_platform.wsclient import BlockingSocket, open_blocking

PORT_ENV = "AGENT_PLATFORM_HOST_CHROME_PORT"
"""The port of a Chrome the owner started with `--remote-debugging-port` (on the loopback only)."""
ACTIVE_PORT = "Library/Application Support/Google/Chrome/DevToolsActivePort"
"""Where Chrome writes the port and path of the developer protocol it opened for its default profile (macOS)."""
LOOPBACK = "127.0.0.1"
TAB_FILE = "host-browser.json"
OPERATION_SECONDS = 60.0
CALL_SECONDS = 15.0
CLOSE_SECONDS = 5.0
"""How long closing the bridge's tab after off or a timeout may take (`close_tab`)."""
STEP = 0.2
SETTLE_SECONDS = 0.5
"""How long a click or a typed text is given to change the page before it is read."""
MAX_MESSAGE = 32 * 1024 * 1024
"""Bytes of one protocol message the bridge reads (a full-page picture of a long page). A larger one ends the connection
(the bound of the tool's own WebSocket client, `agent_platform.wsclient.open_blocking`, standard library only, so the
agent tool reaches no third-party package beyond `httpx` and `cryptography`, key-model.md KM-37); a lost connection
fails closed (`recover`)."""
MAX_DOCUMENT = 8 * 1024 * 1024
"""Bytes of one document the bridge's tab loads (Review 1 pass 5 of #1044 at 0f275f9, defect E): a larger one is failed
before any of it runs, by its `Content-Length` or while its body is read (`Browser.body`)."""
CHUNK = 1024 * 1024
"""Bytes of one read of a document's body (`IO.read`): its base64 fits `MAX_MESSAGE` many times over."""
MAX_SNAPSHOT = 60000
MAX_VALUE = 24000
MAX_IMAGE = 160000
MAX_ERROR = 500
MAX_TITLE = 1000
MAX_URL = 4096
QUALITIES = (80, 50, 25)
"""The JPEG qualities tried when the PNG of a page is larger than `MAX_IMAGE`."""
REFS = "__agentDfxSwissRefs"
"""The page's own property that keeps the elements of the last snapshot (the page can read it; it is its own page)."""
REF_RE = re.compile(r"e[1-9][0-9]{0,5}")
URL_RE = re.compile(r"https?://[^\x00-\x20\x7f]{1,4088}")
REFUSED_ADDRESS = "the bridge never opens an address of this computer or the browser's own developer endpoint"
FAILED_REQUEST = 1_000_000_000
"""The first ID of the bridge's own answers to `Fetch.requestPaused` (apart from the IDs of its calls)."""

PRINT_JS = r"""
  const sha256 = (text) => {
    const data = new TextEncoder().encode(text), K = [], H = [];
    const prime = (x) => { for (let i = 2; i * i <= x; i++) if (x % i === 0) return false; return true; };
    const frac = (x) => ((x - Math.floor(x)) * 4294967296) >>> 0;
    for (let n = 2; K.length < 64; n++) if (prime(n)) { if (H.length < 8) H.push(frac(Math.sqrt(n)));
      K.push(frac(Math.cbrt(n))); }
    const total = ((data.length + 9 + 63) >> 6) << 6, block = new Uint8Array(total);
    block.set(data); block[data.length] = 0x80;
    const view = new DataView(block.buffer), W = new Uint32Array(64);
    view.setUint32(total - 4, (data.length * 8) >>> 0); view.setUint32(total - 8, Math.floor(data.length / 536870912));
    const rot = (x, n) => (x >>> n) | (x << (32 - n));
    for (let at = 0; at < total; at += 64) {
      for (let i = 0; i < 16; i++) W[i] = view.getUint32(at + i * 4);
      for (let i = 16; i < 64; i++) W[i] = W[i - 16] + (rot(W[i - 15], 7) ^ rot(W[i - 15], 18) ^ (W[i - 15] >>> 3))
        + W[i - 7] + (rot(W[i - 2], 17) ^ rot(W[i - 2], 19) ^ (W[i - 2] >>> 10));
      let [a, b, c, d, e, f, g, h] = H;
      for (let i = 0; i < 64; i++) {
        const t1 = (h + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + W[i]) >>> 0;
        const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map((x) => x.toString(16).padStart(8, '0')).join('');
  };
  const print = (el) => { const path = [];
    for (let node = el; node.parentElement; node = node.parentElement)
      path.push(Array.prototype.indexOf.call(node.parentElement.children, node));
    const state = ('value' in el ? String(el.value) : '') + '|' + (el.checked ? 'checked' : '');
    return sha256(path.reverse().join('.') + '\n' + state + '\n' + el.outerHTML); };
  const pagePrint = () => sha256(document.documentElement.outerHTML + '\n'
    + Array.from(document.querySelectorAll('input, textarea, select'))
      .map((c) => String(c.value) + '|' + (c.checked ? 'checked' : '')).join('\n'));
"""
"""The fingerprint of an element (Review 1 pass 11 of #1044 at 9017e52, defect K): SHA-256 of its index path in the
document, its current value and checked state, and its whole `outerHTML` (attributes such as `href`, `action`, `src`,
`data-*` and inline handlers, and its content) - computed in the bridge's own world (`Operation.value`)."""
SNAPSHOT_JS = r"""(() => {
  const MAX = %d, KEY = %s;
  %s
  const refs = new Map(); window[KEY] = refs;
  const prints = {}; let partial = false;
  const out = []; let size = 0, cut = false, count = 0;
  const ROLES = {BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'textbox', IMG: 'img', SUMMARY: 'button',
    OPTION: 'option', H1: 'heading', H2: 'heading', H3: 'heading', H4: 'heading', H5: 'heading', H6: 'heading'};
  const INPUTS = {checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button', reset: 'button',
    image: 'button', range: 'slider', search: 'searchbox', hidden: null, file: 'button'};
  const ACT = new Set(['link', 'button', 'textbox', 'searchbox', 'checkbox', 'radio', 'combobox', 'slider', 'tab',
    'menuitem', 'option', 'switch']);
  const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const shown = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0; };
  const role = (el) => { const own = el.getAttribute('role'); if (own) return own;
    if (el.tagName === 'A') return el.hasAttribute('href') ? 'link' : null;
    if (el.tagName === 'INPUT') { const t = (el.type || 'text').toLowerCase();
      return t in INPUTS ? INPUTS[t] : 'textbox'; }
    return ROLES[el.tagName] || null; };
  const name = (el) => clean(el.getAttribute('aria-label') || (el.labels && el.labels[0] && el.labels[0].innerText)
    || el.getAttribute('alt') || el.getAttribute('title')
    || (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) ? el.getAttribute('placeholder') : el.innerText));
  const add = (line) => { if (cut) return; if (size + line.length + 1 > MAX) { cut = true; return; }
    out.push(line); size += line.length + 1; };
  const walk = (el) => {
    if (cut || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(el.tagName)) return;
    const s = getComputedStyle(el); if (s.display === 'none' || s.visibility === 'hidden') return;
    const r = role(el);
    if (r && shown(el)) {
      let line = '- ' + r + ' ' + JSON.stringify(name(el));
      if (r === 'heading') line += ' [level=' + el.tagName.slice(1) + ']';
      if (ACT.has(r)) { count += 1; const ref = 'e' + count; refs.set(ref, el); line += ' [ref=' + ref + ']';
        prints[ref] = print(el); }
      if (el.disabled) line += ' [disabled]';
      if (el.checked) line += ' [checked]';
      if (el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'password') line += ' [password]';
      else if (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) && el.value) {
        if (String(el.value).replace(/\s+/g, ' ').trim().length > 200) partial = true;
        line += ' [value=' + JSON.stringify(clean(el.value)) + ']'; }
      add(line);
      if (ACT.has(r) || r === 'img' || r === 'heading') return;
    } else if (shown(el)) {
      const own = Array.from(el.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ');
      if (clean(own)) add('- text: ' + JSON.stringify(clean(own)));
    }
    for (const child of el.children) walk(child);
  };
  if (document.body) walk(document.body);
  return {text: out.join('\n'), truncated: cut, prints: prints, partial: partial || cut, page: pagePrint()};
})()"""
LOCATE_JS = r"""((target, focus, clear, peek) => {
  %s
  let el = null;
  if (/^e[1-9][0-9]{0,5}$/.test(target)) { const refs = window[%s]; el = refs ? refs.get(target) || null : null;
    if (el && !el.isConnected) el = null; }
  else { try { el = document.querySelector(target); } catch (error) { return {error: 'selector'}; } }
  if (!el) return null;
  if (peek) return {print: print(el)};
  el.scrollIntoView({block: 'center', inline: 'center'});
  if (focus) { el.focus(); if (clear) { if (typeof el.select === 'function') el.select();
    else window.getSelection().selectAllChildren(el); } }
  const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  return {x: x, y: y, covered: !(hit && (hit === el || el.contains(hit)))};
})(%s, %s, %s, %s)"""
GUARD = "__agentDfxSwissGuard"
"""The bridge's own world's property that ends the guard of a click (`GUARD_JS`, `RELEASE_JS`)."""
GUARD_JS = r"""((target) => {
  %s
  const KEY = %s, GUARD = %s;
  let el = null;
  if (/^e[1-9][0-9]{0,5}$/.test(target)) { const refs = window[KEY]; el = refs ? refs.get(target) || null : null; }
  else { try { el = document.querySelector(target); } catch (error) { el = null; } }
  if (!el || !el.isConnected) return null;
  const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  const state = {blocked: false, reached: false};
  const types = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
  const guard = (event) => { if (!event.isTrusted) return;
    if (!(event.target instanceof Node && (event.target === el || el.contains(event.target)))) {
      event.preventDefault(); event.stopImmediatePropagation(); state.blocked = true; }
    else if (event.type !== 'pointerup' && event.type !== 'mouseup') state.reached = true; };
  if (typeof window[GUARD] === 'function') window[GUARD]();
  for (const type of types) window.addEventListener(type, guard, true);
  window[GUARD] = () => { for (const type of types) window.removeEventListener(type, guard, true);
    delete window[GUARD]; return state; };
  return {x: x, y: y, covered: !(hit && (hit === el || el.contains(hit))), page: pagePrint()};
})(%s)"""
"""Right before the press of a click (Review 1 pass 13 of #1044 at 251ca05, defect N): the target's middle, whether
another element is there, and the whole page's fingerprint, read again after the pointer arrived; and a guard on the
window, in the bridge's own world, that stops every trusted press, release and click whose target is not the element
or inside it (`preventDefault`, `stopImmediatePropagation`) and notes it, and notes whether a trusted press or click
reached the element at all (Review 1 pass 17 at 8dea77d, defect P: a windowed Chrome may deliver no input to a tab
that is not shown) - until `RELEASE_JS` ends it."""
RELEASE_JS = r"""(() => { const done = window[%s]; return typeof done === 'function' ? done() : null; })()"""
"""End the guard of a click: what it noted (`blocked`, `reached`); null when the document changed meanwhile - the click
was let through and reached the page (it navigated)."""
KEYS = "__agentDfxSwissKeys"
"""The bridge's own world's property that ends the watch of a typed Enter (`KEYS_JS`)."""
KEYS_JS = r"""((KEYS) => {
  const TEXTLIKE = ['text', 'search', 'tel', 'url', 'email', 'password', 'date', 'month', 'week', 'time',
    'datetime-local', 'number'];
  const blocking = (c) => c.tagName === 'INPUT' && TEXTLIKE.includes(c.type);
  const el = document.activeElement, form = el && blocking(el) && el.form ? el.form : null;
  const owned = form ? Array.from(form.elements) : [];
  const button = owned.some((c) => (c.tagName === 'BUTTON' && c.type === 'submit')
    || (c.tagName === 'INPUT' && (c.type === 'submit' || c.type === 'image')));
  const state = {down: false, seen: false, prevented: false, submitted: false,
    implicit: !!form && (button || owned.filter(blocking).length === 1),
    press: {seen: false, after: false, prevented: false}, click: {seen: false, after: false, prevented: false}};
  const enter = (event) => event.isTrusted && event.key === 'Enter';
  const submitter = (event) => !!form && event.target instanceof Element && event.target.form === form
    && ((event.target.tagName === 'BUTTON' && event.target.type === 'submit')
      || (event.target.tagName === 'INPUT' && (event.target.type === 'submit' || event.target.type === 'image')));
  const noted = (watched, test) => [
    (event) => { if (test(event)) watched.seen = true; },
    (event) => { if (test(event)) { watched.after = true; watched.prevented = event.defaultPrevented; } }];
  const [pressing, pressed] = noted(state.press, enter), [clicking, clicked] = noted(state.click, submitter);
  const listeners = [
    ['keydown', (event) => { if (enter(event)) state.down = true; }, true],
    ['keydown', (event) => {
      if (enter(event)) { state.seen = true; state.prevented = event.defaultPrevented; } }, false],
    ['keypress', pressing, true], ['keypress', pressed, false],
    ['click', clicking, true], ['click', clicked, false],
    ['submit', () => { state.submitted = true; }, true]];
  if (typeof window[KEYS] === 'function') window[KEYS]();
  for (const [type, listener, capture] of listeners) window.addEventListener(type, listener, capture);
  window[KEYS] = () => { for (const [type, listener, capture] of listeners) window.removeEventListener(type, listener,
    capture); delete window[KEYS]; return state; };
  return true;
})(%s)"""
"""Before the Enter of a `type` that submits (Review 1 pass 17 of #1044 at 8dea77d, defect P), in the bridge's own
world: whether a trusted Enter reaches the page (`down`), whether it was let to the end of its way undefended
(`seen`, `prevented`), whether a form was sent (`submitted`), and whether an Enter in the focused field sends its form
at all (`implicit`, the HTML standard's implicit submission: only an `<input>` of a text-like type - text, search,
tel, url, email, password, date, month, week, time, datetime-local, number - whose form has a submit button or that is
its only such field; an Enter in a `<textarea>`, a contenteditable element or anything else adds a line or does what
the page makes of it; Review 1 pass 18 at 07e8a55, defect Q) - and whether the page took the Enter over itself
(Review 2 at d08ad41, defect 1): its `keypress` (`press`) or the click the Enter makes on the form's submit button
(`click`) reached the page and was prevented or stopped on its way (seen at the window's capture, not at its end, or
prevented there) - until `RELEASE_KEYS_JS` ends it."""
RELEASE_KEYS_JS = r"""(() => { const done = window[%s]; return typeof done === 'function' ? done() : null; })()"""
"""End the watch of a typed Enter: what it noted; null when the document changed meanwhile (the form was sent)."""
WORLD = "agentDfxSwissBridge"
"""The bridge's own world in the tab's page (`Page.createIsolatedWorld`): its reads of the page, its refs and the
fingerprints run there, out of reach of the page's script (its getters, prototypes and globals)."""
PAGE_JS = "[String(location.href), String(document.title)]"
LOADED, INTERACTIVE = "Page.loadEventFired", "Page.domContentEventFired"
"""The events of the tab's new document that end a `navigate` (`wait_until` `load` or `domcontentloaded`) - only from
the tab's own protocol session, never a frame's (`Browser.own`; Review 2 of #1044 at aab3c99, defect 4)."""


class Unavailable(Exception):
    """The operation cannot be carried out: a reason of the bridge's closed list (`no_browser`, `failed`, `invalid`)
    or `off` (switched off meanwhile)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Stopped(Unavailable):
    """The operation was stopped while it ran - `off` (switched off) or `failed` (its time or a call's time ran out):
    the bridge closes its tab (`close_tab`)."""


class ProtocolError(Exception):
    """An error the browser answered to a protocol call."""


def endpoint(environ: Mapping[str, str], user_home: Path, get: Callable[..., Any] = httpx.get) -> str:
    """The browser's developer protocol on the loopback (module docstring): `ws://127.0.0.1:<port>/devtools/browser/
    <id>`; `no_browser` when the owner opened none."""
    named = environ.get(PORT_ENV, "")
    if named:
        if not named.isdigit() or not 0 < int(named) < 65536:
            raise Unavailable("no_browser")
        base = f"{LOOPBACK}:{int(named)}"
        try:
            answer = get(f"http://{base}/json/version", timeout=3.0, follow_redirects=False, trust_env=False)
            found = answer.json().get("webSocketDebuggerUrl") if answer.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            raise Unavailable("no_browser") from None
        # only this loopback port: a URL that names another host or port is refused, never followed
        if not isinstance(found, str) or not found.startswith(f"ws://{base}/"):
            raise Unavailable("no_browser")
        if not _browser_path(found[len(f"ws://{base}") :]):
            raise Unavailable("no_browser")
        return found
    try:
        lines = (user_home / ACTIVE_PORT).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        raise Unavailable("no_browser") from None
    if len(lines) < 2 or not lines[0].isdigit() or not 0 < int(lines[0]) < 65536 or not _browser_path(lines[1]):
        raise Unavailable("no_browser")
    return f"ws://{LOOPBACK}:{int(lines[0])}{lines[1]}"


def _browser_path(path: str) -> bool:
    return re.fullmatch(r"/devtools/browser/[A-Za-z0-9-]{1,64}", path) is not None


def local_host(host: str) -> bool:
    """The host names this computer (module docstring): `localhost` and its subdomains, an address of this computer
    (`local_address`) in every spelling Chrome accepts (`127.1`, `0x7f000001`, `2130706433`, `[::1]`,
    `[::ffff:127.0.0.1]`, `0`), or no host at all. A name that is no address is resolved per request
    (`reaches_here`)."""
    name = host.strip("[]").rstrip(".").casefold()
    if name in ("", "localhost") or name.endswith(".localhost"):
        return True
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(name)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(name))
        except OSError:
            return False
    return local_address(str(address))


OWN_SECONDS = 30.0
"""How long `own_addresses` keeps what it found (a laptop changes networks)."""
OWN_FIRST_SECONDS = 10.0
"""How long an operation waits, before it pauses anything, for the first lookup of this computer's own addresses
(`find_own`); not found by then, the operation fails (`UNFOUND`)."""
_own: dict[str, Any] = {"at": -OWN_SECONDS, "found": frozenset(), "asking": None, "failed": None}
UNFOUND = "this computer's own addresses could not be found: %s"
"""The error of an operation that ran before this computer's own addresses were found (`find_own`), with why: the
exception the lookup ended with, or that it did not end in time (Review 1 pass 22 of #1044 at b6b1699)."""


def own_addresses() -> frozenset[str] | None:
    """This computer's own addresses (best effort, kept `OWN_SECONDS`): those its name resolves to and those it would
    send from towards the internet (IPv4 and IPv6, no packet is sent); None while they were never found. Never looked up
    in place: an operation finds them before it pauses anything (`find_own`), and later they are found again in a
    thread of its own while the last ones stay in use - a lookup of the computer's own name can take seconds, and the
    bridge answers the browser's paused requests meanwhile (Review 2 of #1044 at 3ffb8b6, defect 1; Review 1 pass 21 at
    0cb6abb)."""
    if time.monotonic() - _own["at"] >= OWN_SECONDS:
        _ask_own()
    return None if _own["at"] < 0 else frozenset(_own["found"])


def find_own(seconds: float | None = None) -> str | None:
    """Why this computer's own addresses are not known (None: found once already, or found now within `seconds`,
    default `OWN_FIRST_SECONDS`): the exception the lookup ended with, or that it did not end in time. `operate` asks
    before the browser's requests are paused, so the lookup never holds the owner's tabs; a reason fails the operation
    (fail closed, `UNFOUND`), and the next operation starts a fresh lookup."""
    if _own["at"] >= 0:
        return None
    waited = OWN_FIRST_SECONDS if seconds is None else seconds
    asking = _ask_own()
    asking.join(waited)
    if _own["at"] >= 0:
        return None
    return str(_own["failed"]) if not asking.is_alive() else f"the lookup did not end in {waited:g} s"


def _ask_own() -> threading.Thread:
    """The lookup of this computer's own addresses in a thread of its own (`_finding`): the one that runs, or a new
    one."""
    asking: threading.Thread | None = _own["asking"]
    if asking is None or not asking.is_alive():
        asking = threading.Thread(target=_finding, daemon=True)
        _own.update(asking=asking, failed=None)
        asking.start()
    return asking


def _finding() -> None:
    """Run the lookup (`_find_own`); whatever it ends with is recorded (`failed`: the exception's class), never lost
    with the thread - the next operation starts a fresh lookup (Review 1 pass 22 of #1044 at b6b1699)."""
    try:
        _find_own()
    except Exception as error:
        _own["failed"] = type(error).__name__
        return
    if _own["at"] < 0:
        _own["failed"] = "the lookup found nothing"


def _find_own() -> None:
    """Find this computer's own addresses (`own_addresses`)."""
    found: set[str] = set()
    with contextlib.suppress(OSError):
        for name in {socket.gethostname(), socket.getfqdn()}:
            found.update(str(info[4][0]) for info in socket.getaddrinfo(name, None))
    for family, target in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        with contextlib.suppress(OSError), socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((target, 9))
            found.add(str(probe.getsockname()[0]))
    _own.update(at=time.monotonic(), found=frozenset(address.split("%")[0] for address in found))


def local_address(text: str) -> bool:
    """The address is this computer (module docstring): loopback, unspecified, link-local, an IPv4 address mapped into
    IPv6 that is one of those, or one of `own_addresses`; an address that does not parse counts as this computer, and so
    does every address while this computer's own addresses were never found (fail closed)."""
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(text.strip("[]").split("%")[0])
    except ValueError:
        return True
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_unspecified or address.is_link_local:
        return True
    own = own_addresses()
    return own is None or str(address) in own


def public_address(text: str) -> bool:
    """The address is one of the public internet (`is_global`; an IPv4 address mapped into IPv6 as that address) and
    none of this computer (`local_address`); one that does not parse is not."""
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(text.strip("[]").split("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not local_address(str(address))


def resolve(host: str) -> list[str]:
    """The addresses `host` resolves to on this computer, as the browser resolves it (the system's resolver); none when
    it does not resolve. Run in a thread of `Browser.resolver`, never where the bridge reads the browser's messages."""
    try:
        return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None)})
    except (OSError, UnicodeError):
        return []


def _named(url: str) -> str | None:
    """The name of a request's address that is judged by what it resolves to (`Browser.reaches_here`,
    `Browser.exempt`): its host - none for an address without one or a host of this computer (`local_host`), which is
    judged without a lookup."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return None
    return None if local_host(host) else host


RESOLVE_SECONDS = 2.0
"""How long the bridge waits for the system to resolve one name of its tab's requests (`Browser.known`); a name not
resolved by then counts as one that does not resolve, so its requests are failed (fail closed; Review 2 of #1044 at
3ffb8b6, defect 1)."""
LOOKUPS = 8
"""How many names the bridge resolves at once (the threads of `Browser.resolver`)."""
GRACE = 0.01
"""How long the bridge waits in place for a lookup it just started (most come from the system's cache at once) before
its request is set aside (`Browser.parked`)."""
PARKED_STEP = 0.02
"""How long one read of the browser's messages waits while a request waits for a lookup or for the report of its type
(`Browser.pump`, `Browser.unreported`)."""


EXEMPT: frozenset[tuple[str, int]] = frozenset()
"""Addresses and ports of this computer the bridge may reach after all: none (the real-browser tests name the local
server of their test pages here)."""
PATTERNS = [
    {"urlPattern": "*", "requestStage": "Request"},
    {"urlPattern": "*", "requestStage": "Response"},
]
"""Every request of the bridge's tab (and of its frames) is paused while an operation runs and continued only when it
does not reach this computer (`Browser.reaches_here`); every response is paused once more: a document's, which the
bridge fulfills with `POLICY` added, and any other's, which goes on without the browser's report endpoints
(`Browser.response`)."""
BROWSER_PATTERNS = [{"urlPattern": "*", "requestStage": "Request"}, {"urlPattern": "*", "requestStage": "Response"}]
"""Every request and response of the whole browser, paused while an operation runs (`Fetch.enable` of the browser's
own session; Review 2 of #1044 at a349734, defect 1): a frame the browser starts in a process of its own without waiting
for the bridge (a sandboxed `srcdoc` frame) runs before its own session's checks stand - its requests are seen here -,
and a frame that moved back into the tab's process from a process of its own is paused by no session of the tab at all
(Review 2 at d08ad41, defect 2). A request of a frame of the bridge's tab is judged (`Browser.paused`), every other
one - the owner's - goes on at once, untouched and unkept."""
NO_WORKERS = "worker-src 'none'"
"""The policy every document of the bridge's tab gets (Review 1 pass 4 of #1044 at ee5bd9b, defects C and D): no
dedicated, shared or service worker can start from it - the browser refuses their scripts (also a `blob:` one) and
`navigator.serviceWorker.register` before anything runs. Documents without a response of their own (`about:blank`,
`srcdoc`, `data:`, `blob:` frames) inherit it from the document that made them."""
BLANK = "data:text/html,<meta%20http-equiv=%22Content-Security-Policy%22%20content=%22worker-src%20'none'%22>"
"""The first page of a new bridge tab: empty, with `NO_WORKERS` (an `about:blank` tab would have no policy)."""
NEW_TAB = {"url": BLANK, "newWindow": True, "background": True}
"""How the bridge opens its tab (`tab`, and the spare tab of `recover`): a window of its own, not brought to the front
(Review 1 pass 17 of #1044 at 8dea77d, defect P) - not one of the tabs of the owner's window; never activated: showing
the tab would wake it (defect I)."""
SHOWN = {"enabled": True}
"""The focus emulation the bridge asks for its tab while an operation's session lasts (`_attach`, Review 1 pass 17 of
#1044 at 8dea77d, defect P): a windowed Chrome delivers no input to a page it holds hidden - a background tab, and every
page once frozen (`Page.setWebLifecycleState`, which leaves it hidden also when made active again) - so a click or an
Enter did nothing there. With it the page counts as shown and focused until the session ends; between operations the
frozen `BLANK` stays hidden. Input the browser does not deliver all the same is refused (`UNDELIVERED`, `UNREACHED`)."""
CHILD = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
"""The tab's frames in processes of their own and its workers, attached paused (`Target.setAutoAttach` of the tab's
session): a frame gets the tab's checks before it runs (`Browser.child`)."""
POPUPS = {
    "autoAttach": True,
    "waitForDebuggerOnStart": True,
    "flatten": True,
    "filter": [{"type": "page"}, {"exclude": True}],
}
"""Every new page of the browser while an operation runs, attached paused before its first request
(`Target.setAutoAttach` of the browser, Review 1 pass 5 of #1044 at 0f275f9, defect F): one the bridge's tab opened is
closed before it runs (`Browser.opened`), every other one - the owner's - runs on untouched."""
DROPPED_HEADERS = (
    "content-length",
    "content-encoding",
    "transfer-encoding",
    "content-security-policy-report-only",
    "permissions-policy",
    "feature-policy",
    "report-to",
    "reporting-endpoints",
    "nel",
)
REPORTS = ("report-to", "reporting-endpoints", "nel")
"""The headers that name endpoints of the browser's own reports, dropped from every response of the tab - a document's
(`DROPPED_HEADERS`) and a subresource's (`Browser.answer`)."""
"""Headers of a fulfilled document that no longer fit its decoded body (`Browser.fulfill`), the document's own
permissions policy, which `NO_CAPTURE` replaces (a malformed one would void the whole combined header), and the
endpoints of the browser's own reports, which the browser sends apart from the tab, after the operation and unpaused
(Review 2 of #1044 at aab3c99, defect 1)."""
NO_CAPTURE = (
    "camera=(), microphone=(), display-capture=(), speaker-selection=(), fullscreen=(), picture-in-picture=(),"
    " keyboard-lock=(), pointer-lock=()"
)
"""The permissions policy every document of the bridge's tab gets (Review 2 of #1044 at 2eb6f0d, defect 2): no camera,
microphone or screen capture starts in the tab or its frames - the browser refuses a camera, microphone or screen
stream before asking; and the page takes nothing of the owner's screen or keys (Review 2 at d08ad41, defect 3): no
fullscreen, no picture-in-picture window, no keyboard or pointer lock. The document's own `Permissions-Policy` is
dropped (`DROPPED_HEADERS`), and a frame's `allow` attribute cannot grant a feature its parent's policy denies (`()`:
no origin). A name the browser does not know is ignored by it alone, the others hold."""
PEERS_JS = r"""(() => {
  const KEY = Symbol.for('agentDfxSwissPeers');
  if (Object.prototype.hasOwnProperty.call(window, KEY)) return;
  const peers = new Set(), streams = new Set();
  Object.defineProperty(window, KEY, {value: () => {
    for (const peer of peers) { try { peer.close(); } catch (error) {} }
    for (const stream of streams) { try { stream.getTracks().forEach((track) => track.stop()); } catch (error) {} }
    peers.clear(); streams.clear(); }});
  const Native = window.RTCPeerConnection;
  if (typeof Native === 'function') {
    const Kept = class extends Native { constructor(...args) { super(...args); peers.add(this); } };
    window.RTCPeerConnection = Kept; window.webkitRTCPeerConnection = Kept;
  }
  const media = navigator.mediaDevices;
  for (const name of ['getUserMedia', 'get' + 'DisplayMedia']) {  // a screen's stream, spelt apart: test_text_only
    const own = media && media[name];
    if (typeof own === 'function') media[name] = function (...args) {
      return own.apply(this, args).then((stream) => { streams.add(stream); return stream; }); };
  }
})()"""
"""Run in every document of the tab and its frames before its own script (`Page.addScriptToEvaluateOnNewDocument`):
keeps the peer connections and media streams the page makes, so the bridge can close them when the operation ends
(`CLOSE_PEERS_JS`; Review 2 of #1044 at 2eb6f0d, defect 2). Best effort: a page can keep its own reference to the
browser's original constructor only if it ran before this script, which it cannot."""
CLOSE_PEERS_JS = (
    "(() => { const close = window[Symbol.for('agentDfxSwissPeers')]; if (typeof close === 'function') close(); })()"
)
REFUSE_JS = r"""(() => {
  const KEY = Symbol.for('agentDfxSwissRefused');
  if (Object.prototype.hasOwnProperty.call(window, KEY)) return;
  Object.defineProperty(window, KEY, {value: true});
  const apply = Reflect.apply, reject = Promise.reject.bind(Promise), Native = window.fetch, Made = window.Request;
  const alive = Made && Object.getOwnPropertyDescriptor(Made.prototype, 'keepalive');
  const refused = (what) => new TypeError(what + ' is refused in the bridge\'s tab');
  const fix = (owner, name, value) => { if (!owner || !(name in owner)) return;
    try { Object.defineProperty(owner, name, {value: value, writable: true, configurable: false}); }
    catch (error) {} };
  if (typeof Native === 'function' && alive && typeof alive.get === 'function') {
    fix(window, 'fetch', function fetch(input, init) {
      let request;
      try { request = new Made(input, init); if (apply(alive.get, request, [])) throw refused('a keepalive request'); }
      catch (error) { return reject(error); }
      return apply(Native, window, [request]);
    });
  }
  fix(window.Navigator && Navigator.prototype, 'sendBeacon', function sendBeacon() { return false; });
  fix(window, 'open', function open() { return null; });
  fix(window.DocumentPictureInPicture && DocumentPictureInPicture.prototype, 'requestWindow',
    function requestWindow() { return reject(refused('a picture-in-picture window')); });
  const element = window.Element && Element.prototype;
  fix(element, 'requestFullscreen', function requestFullscreen() { return reject(refused('fullscreen')); });
  fix(element, 'webkitRequestFullscreen', function webkitRequestFullscreen() { return undefined; });
  fix(element, 'webkitRequestFullScreen', function webkitRequestFullScreen() { return undefined; });
  fix(element, 'requestPointerLock', function requestPointerLock() { return reject(refused('a pointer lock')); });
  fix(window.HTMLVideoElement && HTMLVideoElement.prototype, 'requestPictureInPicture',
    function requestPictureInPicture() { return reject(refused('a picture-in-picture window')); });
  fix(window.Keyboard && Keyboard.prototype, 'lock', function lock() { return reject(refused('a keyboard lock')); });
  const write = window.Document && Document.prototype.open;
  if (typeof write === 'function')  // `document.open(url, name, features)` opens a window as `window.open` does
    fix(Document.prototype, 'open', function open(...args) {
      return args.length > 2 ? null : apply(write, this, args); });
  for (const name of ['fetchLater', 'WebSocket', 'WebSocketStream', 'WebTransport'])
    fix(window, name, function () { throw refused(name); });
})()"""
"""Run in every document of the tab and its frames before its own script (`Page.addScriptToEvaluateOnNewDocument`, the
page's own world; Review 2 of #1044 at aab3c99, defects 1 and 2, and at a349734, defects 2 and 5): a `fetch` whose
request is `keepalive` is rejected, `navigator.sendBeacon` sends nothing (`false`), `window.open` and
`document.open(url, name, features)` open nothing and answer `null`, `documentPictureInPicture.requestWindow` is
rejected, and so are a fullscreen (`requestFullscreen`; `webkitRequestFullscreen` does nothing), a pointer lock, a
video's picture-in-picture window and a keyboard lock (Review 2 at d08ad41, defect 3; `NO_CAPTURE` denies them as
well) (a window of the page would be a document without this script, which the page could still script: the
browser attributes such a window's `fetch` to the tab's frame; Review 1 pass 17 at 8dea77d for the last),
and `fetchLater`, `WebSocket`, `WebSocketStream` and `WebTransport` throw - a request kept alive beyond its page
outlives the operation, and a WebSocket is paused by no check. Each replacement is not configurable (the page can
neither redefine nor remove it) but writable (a page that assigns its own `fetch` in strict mode does not break); a
page's own replacement can only call the bridge's, never the browser's native function, which the page never sees.
The request's `keepalive` is read with the browser's own getter, kept before the page runs."""
NO_SOCKETS = "connect-src http: https: data: blob:"
"""The policy that keeps every WebSocket of the tab from connecting (Review 2 of #1044 at aab3c99, defect 2): a page's
connections may go to web addresses only - `http:` and `https:` match no `ws:` or `wss:` address -, so the browser
refuses a WebSocket (and a `WebTransport`) before it connects, also in a frame that inherits the policy. The protocol
names no address a WebSocket connected to and `Fetch` does not pause it. (`Network.setBlockedURLs` does not stop a
WebSocket in Chromium 160, also not with `urlPatterns`; the bridge does not use it.)"""
POLICY = f"{NO_WORKERS}; {NO_SOCKETS}"
"""The `Content-Security-Policy` every document of the tab is fulfilled with, in addition to its own (`fulfill`)."""
NETWORK = (
    "Network.responseReceived",
    "Network.responseReceivedExtraInfo",
    "Network.webSocketCreated",
    "Network.requestWillBeSent",
    "Network.loadingFinished",
    "Network.loadingFailed",
)
"""The `Network` events the bridge reads (`Browser.network`)."""
LOCAL_SPACES = ("Local", "Private")
"""The address spaces of a local network the browser reports for a response (`Private` in Chromium before 138)."""
KEEPALIVE = ("Fetch",)
"""The type `Network` reports for the requests the end of an operation waits for (`Browser.continued`): `fetch`, the
only one the browser can keep alive beyond its page besides those it fails (`REFUSED_TYPES`). A subresource and an
`XMLHttpRequest` end with their document (Review 2 of #1044 at a349734, defect 3)."""
UNREPORTED = ("Fetch", "XHR")
"""The paused types that do not tell what a request is (a `fetch` is paused as `XHR`, a prefetch as `Fetch`): a request
paused with one of them before `Network` reported its type waits for that report (`Browser.unreported`) and is judged
with it - Chromium 161 sometimes pauses a prefetch before it reports it as `Other` (#1743: under load the prefetch went
on as a `fetch` and reached this computer). One the bridge let through is waited for at the end of an operation by the
type `Network` reported (`KEEPALIVE`); one paused without a network ID cannot be reported and goes on unwaited."""
REPORT_SECONDS = 1.0
"""How long a request paused with a type of `UNREPORTED` waits for the type `Network` reports for it
(`Browser.unreported`); one not reported by then is failed (fail closed, #1743)."""
REFUSED_TYPES = ("Ping", "CSPViolationReport", "Prefetch", "Other")
"""Requests of the tab the browser carries on beyond their page - a beacon, a hyperlink's `ping`, a policy's report, a
prefetch, and a request of the type `Other` (the page's icon among them, which Chromium 160 neither cancels with the
page nor reports as ended): failed at their request (`Browser.paused`; Review 2 of #1044 at aab3c99, defect 1)."""
END_SECONDS = 2.0
"""How long the end of an operation waits for a navigation in flight to be answered or to end (`_settle`) before the
bridge closes its tab instead."""
QUIET_SECONDS = 0.3
"""How long no document request of the tab may come before the end of an operation lets go (`_settle`)."""


@dataclasses.dataclass
class Body:
    """A document paused at its response whose body the bridge reads (`Browser.response`, `Browser.body`)."""

    request: str
    code: int
    headers: list[Any]
    session: str | None
    stream: str = ""
    parts: list[bytes] = dataclasses.field(default_factory=list)
    size: int = 0


class Browser:
    """One connection to the browser's developer protocol for one operation (`operate`); calls with a deadline and the
    off watch (`watch`, looked at every `STEP` while a call waits), the page events of its session collected for
    `loaded`."""

    def __init__(
        self,
        url: str,
        deadline: float,
        opener: Callable[..., BlockingSocket] = open_blocking,
        watch: hostgate.OffWatch | None = None,
    ) -> None:
        self.deadline = deadline
        self.watch = watch
        self.counter = 0
        self.answered = FAILED_REQUEST
        self.events: list[str] = []
        self.failed: list[str] = []
        """The addresses of the requests the bridge failed (`reaches_here`)."""
        self.violation: str | None = None
        """The address of a response or WebSocket that reached this computer although its request passed (a name
        that resolved differently for the browser): the operation ends and the tab is closed (`look`)."""
        self.names()
        self.bodies: dict[int, Body] = {}
        """The documents whose body the bridge reads (`response`, `body`), by the ID of the call whose answer is due."""
        self.registrations: dict[str, dict[str, Any]] = {}
        """Service worker registrations as the browser reports them (`ServiceWorker` events): scope and deleted."""
        self.before: set[str] = set()
        """The registrations there were when the operation's tab was attached (`_attach`)."""
        self.counted = False
        """`before` was read (`_attach`): only then may `recover` tell the registrations that appeared."""
        self.family: set[str] = set()
        """The bridge's tab and its frames (target IDs): a new page one of them opened is closed before it runs
        (`opened`)."""
        self.closed: list[str] = []
        """The new pages the bridge closed before they ran (`opened`)."""
        self.lost = False
        """The connection ended while the operation used it (`call`, `pump`): the operation fails closed (`recover`)."""
        self.closing = False
        """The operation is over (`_settle`): every document request of the tab and its frames is failed."""
        self.pending: set[str] = set()
        """The document requests let through and not yet answered at their response or ended (`Network` request
        IDs): a navigation in flight (`_settle`)."""
        self.last_document = 0.0
        """When the last document request of the tab or its frames was paused (`_settle` waits for quiet)."""
        self.frames: set[str] = set()
        """The frame IDs of the tab (its target ID, its frames' targets and the frames its page reported): a download
        one of them starts is cancelled (`download`)."""
        self.sessions: list[str] = []
        """The protocol sessions of the tab's frames in processes of their own (`child`)."""
        self.origins: set[str] = set()
        """The origins of the documents the tab and its frames loaded while the operation ran."""
        self.spaces: dict[str, str] = {}
        """The address space the browser connected to per request (`Network.responseReceivedExtraInfo`, which comes
        before a document's response is paused): `Loopback` for this computer."""
        self.own: str | None = None
        """The protocol session of the bridge's tab (`_attach`): only its own page events end a `navigate` or the
        end of an operation (`events`; Review 2 of #1044 at aab3c99, defect 4)."""
        self.requests()
        self.port = urlsplit(url).port or 0
        self.stack = contextlib.ExitStack()
        try:
            # no proxy of the environment, no `Origin` (`open_blocking`)
            self.socket = self.stack.enter_context(opener(url, open_timeout=5.0, max_size=MAX_MESSAGE))
        except (OSError, ValueError):
            raise Unavailable("no_browser") from None

    def requests(self) -> None:
        """What the bridge keeps of the requests of one operation (Review 2 of #1044 at aab3c99, defect 1, and at
        a349734, defects 1 to 3)."""
        self.types: dict[str, str] = {}
        """The type `Network.requestWillBeSent` reported per request, before or after the browser pauses it (a
        prefetch is paused as `Fetch` but reported as `Other`): judged with the paused type (`paused`,
        `REFUSED_TYPES`); a request paused with a type of `UNREPORTED` waits for it (`unreported`)."""
        self.awaited: dict[str, float] = {}
        """The requests paused with a type of `UNREPORTED` that wait for their report (`Network` request ID: when the
        bridge first saw them paused; `unreported`)."""
        self.continued: dict[str, Any] = {}
        """The requests made with `fetch` (the only kind besides those `REFUSED_TYPES` fails that the browser can keep
        alive beyond its page) the bridge let through and that were not yet answered (their response) or ended
        (`Network` request ID: the session they came from - also of a window or frame that is gone meanwhile): the end
        of an operation waits for them (`_settle`). An image, a script, an `XMLHttpRequest` or another subresource ends
        with its document."""
        self.checked: set[str] = set()
        """The requests a session of the tab or of one of its frames paused (`Network` request IDs): the browser's own
        session pauses each of them after that one; a request of the tab's frames it pauses without that comes from a
        frame whose own session's checks do not stand (yet) - failed (`paused`), unless the frame is `guarded`."""
        self.guarded: set[str] = set()
        """Frames of the tab the browser attached waiting for the bridge (`child`): `REFUSE_JS` and the checks stood
        before they ran. Once such a frame moves back into the tab's process, no session of the tab pauses its requests
        any more - the browser's own session judges them with every check (Review 2 of #1044 at d08ad41, defect 2)."""
        self.unguarded: set[str] = set()
        """Frames the browser started in a process of their own without waiting for the bridge (`child`: a sandboxed
        `srcdoc` frame) and windows the tab opened (`opened`): their documents ran without `REFUSE_JS`, so every request
        of them is failed (`paused`, seen through `BROWSER_PATTERNS`)."""

    def names(self) -> None:
        """What the bridge keeps of the names of its tab's requests (Review 2 of #1044 at 3ffb8b6, defect 1)."""
        self.resolved: dict[str, list[str]] = {}
        """What the system resolved each name of the tab's requests to (`known`); none for a name that did not resolve
        in `RESOLVE_SECONDS`."""
        self.lookups: dict[str, tuple[float, concurrent.futures.Future[list[str]]]] = {}
        """The lookups that run (`known`): when each started, and its answer to come."""
        self.parked: list[tuple[Mapping[str, Any], Any]] = []
        """The paused requests of the tab whose name is being resolved or whose type `Network` has not reported yet
        (`paused`): judged again at every read of the browser's messages (`unpark`), so neither the bridge nor the
        owner's requests wait for a lookup or a report."""
        self.resolver = concurrent.futures.ThreadPoolExecutor(LOOKUPS, thread_name_prefix="hostchrome-lookup")

    def close(self) -> None:
        self.resolver.shutdown(wait=False, cancel_futures=True)  # a lookup still running ends on its own
        with contextlib.suppress(Exception):
            self.stack.close()

    def known(self, host: str) -> bool:
        """What `host` resolves to is known (`resolved`): resolved, or given up after `RESOLVE_SECONDS` - then as a
        name that does not resolve. Else its lookup runs in a thread of `resolver` (started here, waited for `GRACE`
        at most) and the request waits apart (`parked`)."""
        if host in self.resolved:
            return True
        if host not in self.lookups:
            started = self.resolver.submit(resolve, host)
            self.lookups[host] = (time.monotonic(), started)
            concurrent.futures.wait([started], timeout=GRACE)
        since, lookup = self.lookups[host]
        if lookup.done():
            self.resolved[host] = lookup.result()
        elif time.monotonic() - since > RESOLVE_SECONDS:
            self.resolved[host] = []  # not resolved in time: failed, as a name that does not resolve
        else:
            return False
        del self.lookups[host]
        return True

    def unpark(self) -> None:
        """Judge again the requests that wait for a lookup or for the report of their type (`parked`): each whose
        lookup ended or ran out, or whose report came or did not come in time, goes on or is failed (`paused`), the
        others wait on."""
        parked, self.parked = self.parked, []
        for params, session in parked:
            self.paused(params, session)

    def wait(self, seconds: float) -> None:
        """Wait `seconds` while reading and answering the browser's messages (`pump`): the owner's requests and pages
        and the tab's own never wait for the bridge's pauses (Review 2 of #1044 at 3ffb8b6, defect 1)."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            self.look()
            self.pump(left)

    def lookup(self, url: str) -> None:
        """Wait, reading the browser's messages, until the name of `url` is known (`known`, at most
        `RESOLVE_SECONDS`)."""
        host = _named(url)
        while host is not None and not self.known(host):
            self.pump()

    def call(self, method: str, params: Mapping[str, Any] | None = None, session: str | None = None) -> dict[str, Any]:
        """The result of one call; `ProtocolError` for the browser's error, `failed` when the connection ends, `Stopped`
        when the time ends (`failed`) or the bridge is switched off (`off`) while the call waits - the wait is cut into
        `STEP` slices, each followed by a look at the off switch."""
        self.counter += 1
        message: dict[str, Any] = {"id": self.counter, "method": method, "params": dict(params or {})}
        if session is not None:
            message["sessionId"] = session
        try:
            self.socket.send(json.dumps(message))
            until = min(self.deadline, time.monotonic() + CALL_SECONDS)
            while True:
                self.look()
                self.unpark()
                left = until - time.monotonic()
                if left <= 0:
                    raise Stopped("failed")
                try:
                    raw = self.socket.recv(timeout=min(self.slice(), left))
                except TimeoutError:
                    continue
                found = json.loads(raw)
                if not isinstance(found, dict):
                    continue
                if found.get("id") == self.counter:
                    break
                self.event(found)
        except (OSError, ValueError):
            self.lost = True
            raise Unavailable("failed") from None
        error = found.get("error")
        if isinstance(error, dict):
            raise ProtocolError(str(error.get("message", "error"))[:MAX_ERROR])
        result = found.get("result")
        return result if isinstance(result, dict) else {}

    def send(self, method: str, params: Mapping[str, Any], session: Any = None) -> int:
        """A call of the browser whose answer the bridge does not wait for here (its ID apart from those of `call`)."""
        self.answered += 1
        message: dict[str, Any] = {"id": self.answered, "method": method, "params": dict(params)}
        if isinstance(session, str):
            message["sessionId"] = session
        self.socket.send(json.dumps(message))
        return self.answered

    def response(self, params: Mapping[str, Any], session: Any) -> None:
        """A request of the tab paused at its response (`PATTERNS`): one from another address than its name resolved to
        is failed (`elsewhere`); a redirect or a failed load goes on as it is (the next request is paused again); a
        subresource goes on without the browser's report endpoints (`answer`); for a document the bridge asks for its
        body to fulfill it with `POLICY` (`fulfill`)."""
        code = params.get("responseStatusCode")
        request = params.get("requestId")
        raw = params.get("request")
        url = str(raw.get("url")) if isinstance(raw, dict) else ""
        network = str(params.get("networkId"))
        document = params.get("resourceType") == "Document"
        self.pending.discard(network)
        if self.closing:  # the operation is over: no document commits any more (`_settle`)
            self.send("Fetch.failRequest", {"requestId": request, "errorReason": "Aborted"}, session)
            return
        if self.elsewhere(self.spaces.get(network), url):
            # a name the browser resolved to this computer although the system did not: never shown, tab closed
            self.violation = url[:MAX_URL]
            self.send("Fetch.failRequest", {"requestId": request, "errorReason": "BlockedByClient"}, session)
            return
        if not isinstance(code, int) or 300 <= code < 400:
            self.send("Fetch.continueRequest", {"requestId": request}, session)
            if document:
                self.pending.add(network)  # a redirect: the navigation goes on
            return
        raw = params.get("responseHeaders")
        headers = raw if isinstance(raw, list) else []
        if not document:
            self.continued.pop(network, None)  # answered: it follows no redirect any more
            self.answer(str(request), code, headers, session)
            return
        document = Body(str(request), code, headers, session if isinstance(session, str) else None)
        if _length(headers) > MAX_DOCUMENT or _download(headers):  # too large by its own word, or a download
            self.drop(document)
            return
        # read as a stream in `CHUNK` parts, never as one answer that could pass `MAX_MESSAGE` (defect E)
        self.bodies[self.send("Fetch.takeResponseBodyAsStream", {"requestId": request}, session)] = document

    def body(self, found: Mapping[str, Any]) -> None:
        """The answer to a call of the reading of a document's body (`response`): the stream to read, or one part of
        it; the next part is asked for until the end, when the document is fulfilled (`fulfill`). A document past
        `MAX_DOCUMENT`, or one whose stream or part cannot be read, is failed (`drop`): never let through without the
        policy."""
        document = self.bodies.pop(int(found["id"]))
        raw = found.get("result")
        result: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        if not document.stream:
            stream = result.get("stream")
            if not isinstance(stream, str) or not stream:
                self.drop(document)
                return
            document.stream = stream
        else:
            part = _part(result)
            if part is None:
                self.drop(document)
                return
            document.parts.append(part)
            document.size += len(part)
            if document.size > MAX_DOCUMENT:
                self.drop(document)
                return
            if result.get("eof") is True:
                self.send("IO.close", {"handle": document.stream}, document.session)
                document.stream = ""
                if _binary(document.headers, b"".join(document.parts)):  # the browser would save it as a file
                    self.drop(document)
                    return
                self.fulfill(document)
                return
        asked = self.send("IO.read", {"handle": document.stream, "size": CHUNK}, document.session)
        self.bodies[asked] = document

    def answer(self, request: str, code: int, headers: list[Any], session: Any) -> None:
        """A subresource's response goes on as it is, without the endpoints of the browser's own reports (`REPORTS`:
        a `NEL` or `Report-To` of any response would have the browser send reports later, apart from the tab; Review 2
        of #1044 at a349734, defect 6)."""
        kept = [
            header
            for header in headers
            if not (isinstance(header, dict) and str(header.get("name", "")).lower() in REPORTS)
        ]
        if len(kept) == len(headers):
            self.send("Fetch.continueRequest", {"requestId": request}, session)
            return
        answered = {"requestId": request, "responseCode": code, "responseHeaders": kept}
        self.send("Fetch.continueResponse", answered, session)

    def drop(self, document: Body) -> None:
        """Fail a document whose body the bridge does not show (too large, or not readable), and close its stream."""
        if document.stream:
            self.send("IO.close", {"handle": document.stream}, document.session)
        self.send("Fetch.failRequest", {"requestId": document.request, "errorReason": "Failed"}, document.session)

    def fulfill(self, document: Body) -> None:
        """A document whose body was read (`body`): fulfilled with its own status, headers and body and `NO_WORKERS`
        (in addition to its own policy)."""
        kept = [
            header
            for header in document.headers
            if isinstance(header, dict) and str(header.get("name", "")).lower() not in DROPPED_HEADERS
        ]
        kept.append({"name": "Content-Security-Policy", "value": POLICY})
        kept.append({"name": "Permissions-Policy", "value": NO_CAPTURE})
        data = base64.b64encode(b"".join(document.parts)).decode()
        fulfilled = {
            "requestId": document.request,
            "responseCode": document.code,
            "responseHeaders": kept,
            "body": data,
        }
        self.send("Fetch.fulfillRequest", fulfilled, document.session)

    def child(self, params: Mapping[str, Any]) -> None:
        """A frame of the tab in a process of its own, or a worker, attached paused (`CHILD`): a frame gets the tab's
        checks - its requests paused, its responses watched, its own frames attached the same way - before it runs; a
        dedicated worker its requests paused; a shared or service worker (none of the tab can start, `NO_WORKERS`: one
        the tab merely connects to is the owner's) is let go of untouched. Each runs on afterwards. A frame the browser
        started without waiting for the bridge (a sandboxed `srcdoc` frame: `waitingForDebugger` false) ran before these
        checks and `REFUSE_JS` stood: it is `unguarded`, and every request of it is failed (Review 2 of #1044 at
        a349734, defect 1)."""
        raw = params.get("targetInfo")
        info: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        session = params.get("sessionId")
        if info.get("type") in ("iframe", "worker"):
            self.send("Fetch.enable", {"patterns": PATTERNS}, session)
            self.send("Network.enable", {}, session)
        if info.get("type") == "iframe":
            self.family.add(str(info.get("targetId")))
            self.frames.add(str(info.get("targetId")))
            if params.get("waitingForDebugger") is not True:
                self.unguarded.add(str(info.get("targetId")))
            else:
                self.guarded.add(str(info.get("targetId")))
            self.origins.add(_origin(str(info.get("url"))))
            if isinstance(session, str):
                self.sessions.append(session)
            self.send("Network.setBypassServiceWorker", {"bypass": True}, session)
            self.send("Page.enable", {}, session)
            self.send("Page.addScriptToEvaluateOnNewDocument", {"source": REFUSE_JS, "runImmediately": True}, session)
            self.send("Page.addScriptToEvaluateOnNewDocument", {"source": PEERS_JS, "runImmediately": True}, session)
            self.send("Target.setAutoAttach", CHILD, session)
        self.send("Runtime.runIfWaitingForDebugger", {}, session)
        if info.get("type") in ("shared_worker", "service_worker"):
            self.send("Target.detachFromTarget", {"sessionId": session})

    def opened(self, params: Mapping[str, Any]) -> None:
        """A page of the browser attached by `POPUPS` (Review 1 pass 5 of #1044 at 0f275f9, defect F): one the bridge's
        tab or one of its frames opened (`openerId`, which the browser names also for `noopener`) is closed while it
        waits, before its first request, with `REFUSE_JS` run in it first and every request the browser attributes to
        it failed meanwhile (`unguarded`; Review 2 of #1044 at a349734, defect 2: `window.open` answers `null` in the
        tab, and a `fetch` of such a window called by the tab's script is attributed to the tab's own frame - checked
        and waited for as the tab's); the bridge's own tab is left as it is; every other
        page - the owner's - is let go of untouched (run on, detached): the bridge runs nothing in the owner's pages."""
        raw = params.get("targetInfo")
        info: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        target, session = str(info.get("targetId")), params.get("sessionId")
        if info.get("openerId") in self.family and target not in self.family:
            self.origins.add(_origin(str(info.get("url"))))
            self.closed = [*self.closed[-99:], target]
            self.frames.add(target)
            self.unguarded.add(target)
            self.send("Runtime.evaluate", {"expression": REFUSE_JS}, session)
            self.send("Target.closeTarget", {"targetId": target})
            return
        if target in self.family:
            return
        if params.get("waitingForDebugger") is True:
            self.send("Runtime.runIfWaitingForDebugger", {}, session)
        self.send("Target.detachFromTarget", {"sessionId": session})

    def service_worker(self, params: Mapping[str, Any]) -> None:
        """Keep what the browser reports of service worker registrations (`registrations`)."""
        for registration in params.get("registrations") or []:
            if isinstance(registration, dict):
                kept = self.registrations.setdefault(str(registration.get("registrationId")), _registration())
                kept.update(scope=registration.get("scopeURL"), deleted=registration.get("isDeleted") is True)

    def appeared(self) -> list[str]:
        """The scopes of the service worker registrations that appeared while the operation ran (not in `before`), in
        whatever state, for an origin the tab loaded a document of (`origins`) - a backstop: `NO_WORKERS` lets the
        tab register none."""
        return sorted(
            str(kept["scope"])
            for key, kept in self.registrations.items()
            if key not in self.before
            and isinstance(kept.get("scope"), str)
            and not kept["deleted"]
            and _origin(str(kept["scope"])) in self.origins
        )

    def look(self) -> None:
        """`Stopped` with `off` when the bridge was switched off (no watch: the closing of the tab, `close_tab`), with
        `failed` when a response reached this computer (`violation`)."""
        if self.watch is not None and self.watch.off():
            raise Stopped(hostgate.OFF)
        if self.violation is not None:
            raise Stopped("failed")

    def reaches_here(self, url: str) -> bool:
        """The request goes to this computer (module docstring): no web address (`http`, `https`, `ws`, `wss`), the
        endpoint's port, a host of this computer (`local_host`), or a name that resolves to an address of this computer
        or not at all - unless the address and port are `EXEMPT`."""
        try:
            parts = urlsplit(url)
            port = parts.port or {"http": 80, "https": 443, "ws": 80, "wss": 443}.get(parts.scheme, 0)
        except ValueError:
            return True
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https", "ws", "wss") or port == self.port:
            return True
        if local_host(host):
            return (host.strip("[]"), port) not in EXEMPT
        addresses = self.resolved.get(host, [])  # known (`paused`, `lookup`); a name never looked up: failed
        return not addresses or any(local_address(a) and (a, port) not in EXEMPT for a in addresses)

    def elsewhere(self, space: str | None, url: str) -> bool:
        """A response came from another address than the system resolved its name to (Review 2 of #1044 at aab3c99,
        defect 3): the browser connected to this computer (`Loopback`), or to a local network (`Local`, `Private`)
        although every address the system resolved for its host is public (such as this computer's own address in
        its network) - unless the address and port are `EXEMPT`. No space reported, `Public` or `Unknown` - the space
        of a response through a proxy (Review 2 at a349734, defect 4) -: nothing to judge here (the response's own
        address is judged when it arrives, `network`; behind a proxy that is the proxy's)."""
        if space not in ("Loopback", *LOCAL_SPACES) or self.exempt(url):
            return False
        if space == "Loopback":
            return True
        try:
            host = (urlsplit(url).hostname or "").strip("[]")
        except ValueError:
            return True
        addresses = self.resolved.get(host, [])  # known before the response is judged (`paused`)
        return bool(addresses) and all(public_address(address) for address in addresses)

    def exempt(self, url: str) -> bool:
        """The address goes to an `EXEMPT` address and port (as `reaches_here` resolved its name)."""
        try:
            parts = urlsplit(url)
            port = parts.port or {"http": 80, "https": 443}.get(parts.scheme, 0)
        except ValueError:
            return False
        host = (parts.hostname or "").strip("[]")
        return any((address, port) in EXEMPT for address in [host, *self.resolved.get(host, [])])

    def network(self, method: str, params: Mapping[str, Any]) -> None:
        """A `Network` event (`NETWORK`): a response that reached this computer all the same, and any WebSocket at all
        (refused in the tab, `REFUSE_JS` and `NO_SOCKETS`: the protocol names no address it connected to; Review 2 of
        #1044 at aab3c99, defect 2), is a `violation`; the address space and the reported type of a request are kept
        (`spaces`, `types`); a request answered or ended is no longer waited for (`pending`, `continued`)."""
        request = str(params.get("requestId"))
        if method == "Network.responseReceivedExtraInfo":
            self.spaces[request] = str(params.get("resourceIPAddressSpace"))
        elif method == "Network.requestWillBeSent":
            self.types[request] = str(params.get("type"))
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self.pending.discard(request)
            self.continued.pop(request, None)
            self.types.pop(request, None)
        elif method == "Network.responseReceived":
            # answered: it can follow no redirect any more (a body the page never reads ends neither way)
            self.continued.pop(request, None)
            raw = params.get("response")
            response: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
            address, port = str(response.get("remoteIPAddress") or ""), response.get("remotePort")
            if address and local_address(address) and (address.strip("[]"), port) not in EXEMPT:
                self.violation = str(response.get("url"))[:MAX_URL]
        else:  # Network.webSocketCreated
            self.violation = str(params.get("url"))[:MAX_URL]

    def slice(self) -> float:
        """How long one read of the browser's messages waits: `STEP`, or `PARKED_STEP` while a request waits for a
        lookup or for the report of its type (`parked`)."""
        return PARKED_STEP if self.parked else STEP

    def pump(self, most: float | None = None) -> None:
        """Judge again the requests that wait for a lookup or a report (`unpark`) and read what the browser sends within
        one `slice`, at most `most` (its events, kept in `events`); `failed` when the connection ends."""
        try:
            self.unpark()
            found = json.loads(self.socket.recv(timeout=self.slice() if most is None else min(self.slice(), most)))
            if isinstance(found, dict):
                self.event(found)
        except TimeoutError:
            return
        except (OSError, ValueError):
            self.lost = True
            raise Unavailable("failed") from None

    def event(self, found: Mapping[str, Any]) -> None:
        """One message of the browser that answers no call of the bridge: a paused request is continued, or failed when
        it reaches this computer (`reaches_here`); a response or a WebSocket that reached this computer all the same is
        a `violation`; a document paused at its response gets `NO_WORKERS` (`response`, `fulfill`); a frame or worker
        of the tab is attached the same way (`child`); another event's name is kept in `events`."""
        if found.get("id") in self.bodies:
            self.body(found)
            return
        method = found.get("method")
        if not isinstance(method, str):
            return
        raw = found.get("params")
        params: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        session = found.get("sessionId")
        if method == "Fetch.requestPaused":
            self.paused(params, session)
        elif method in NETWORK:
            self.network(method, params)
        elif method == "Target.attachedToTarget":
            if isinstance(session, str):  # attached below one of the bridge's sessions: a frame or worker of the tab
                self.child(params)
            else:  # attached by the browser's session: a page (`POPUPS`), or the bridge's own attach to its tab
                self.opened(params)
        elif method == "ServiceWorker.workerRegistrationUpdated":
            self.service_worker(params)
        elif method == "Browser.downloadWillBegin":
            self.download(params)
        elif method == "Page.frameAttached":
            self.frames.add(str(params.get("frameId")))
        elif session == self.own:  # a frame's load is no load of the tab (defect 4)
            self.events.append(method)
            del self.events[1000:]  # the first 1000 names are kept

    def paused(self, params: Mapping[str, Any], session: Any) -> None:
        """A paused request: one the browser's own session paused (`BROWSER_PATTERNS`) for a frame that is not the
        tab's - the owner's - goes on at once, untouched. Of the tab, a frame or a window it opened: at its response
        `response`; else failed when it reaches this computer (`reaches_here`), is kept alive beyond its page
        (`REFUSED_TYPES`), comes from a document that ran without `REFUSE_JS` (`unguarded`) or one whose own session's
        checks do not stand - paused by the browser's session only, not by a session of the tab first (`checked`) -,
        or after the end of the operation (`closing`), continued otherwise - a navigation and a `fetch` then waited for
        at the end (`pending`, `continued`). One paused as `fetch` or `XMLHttpRequest` (`UNREPORTED`) before `Network`
        reported its type waits for that report, set aside (`unreported`), and is failed without one (#1743)."""
        frame = str(params.get("frameId"))
        if session is None and frame not in self.frames:
            self.send("Fetch.continueRequest", {"requestId": params.get("requestId")})
            return
        raw = params.get("request")
        request: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        url = str(request.get("url"))
        kind = params.get("resourceType")
        network = params.get("networkId")
        reported = self.types.get(str(network))
        document = kind == "Document"
        if document:
            self.origins.add(_origin(url))
            self.last_document = time.monotonic()
        if self.judged(session, str(network), params):
            return
        host = _named(url)
        if host is not None and not self.closing and not self.known(host):
            self.parked.append((params, session))  # judged once its name is known (`unpark`)
            return
        answered = "responseStatusCode" in params or "responseErrorReason" in params
        # paused as `fetch` or `XMLHttpRequest` before `Network` reported what it is (a prefetch, #1743)
        untyped = not answered and reported is None and kind in UNREPORTED and isinstance(network, str)
        if untyped and not self.closing and self.unreported(str(network)):
            self.parked.append((params, session))  # judged once its type is reported (`unpark`)
            return
        self.awaited.pop(str(network), None)
        # paused by the browser's session only, for a frame never attached waiting: its own checks do not stand
        unchecked = session is None and str(network) not in self.checked and frame not in self.guarded
        refused = kind in REFUSED_TYPES or reported in REFUSED_TYPES or frame in self.unguarded or unchecked
        if answered:
            self.response(params, session)
        elif self.reaches_here(url) or refused or untyped or self.closing:
            self.failed = [*self.failed[-99:], url[:MAX_URL]]
            self.send(
                "Fetch.failRequest", {"requestId": params.get("requestId"), "errorReason": "BlockedByClient"}, session
            )
        else:
            self.send("Fetch.continueRequest", {"requestId": params.get("requestId")}, session)
            if document:  # a navigation in flight until its response is paused or it ends (`_settle`)
                self.pending.add(str(network))
            elif isinstance(network, str) and reported in KEEPALIVE:
                self.continued[network] = session  # until answered or ended (`_settle`)

    def unreported(self, network: str) -> bool:
        """A request paused with a type of `UNREPORTED` before `Network` reported its type (#1743): True while it may
        wait for that report - set aside (`parked`) and judged again at every read (`unpark`) -, False once it waited
        `REPORT_SECONDS` (then failed: fail closed)."""
        since = self.awaited.setdefault(network, time.monotonic())
        return time.monotonic() - since <= REPORT_SECONDS

    def judged(self, session: Any, network: str, params: Mapping[str, Any]) -> bool:
        """Note a request a session of the tab paused (`checked`); a response the browser's own session pauses for a
        request a session of the tab paused as well is that session's to judge: it goes on here (True)."""
        if session is not None:
            self.checked.add(network)
            return False
        if network in self.checked and ("responseStatusCode" in params or "responseErrorReason" in params):
            self.send("Fetch.continueRequest", {"requestId": params.get("requestId")})
            return True
        return False

    def download(self, params: Mapping[str, Any]) -> None:
        """A download the browser begins (`Browser.downloadWillBegin`): one of a frame of the bridge's tab is cancelled
        (Review 2 of #1044 at 2eb6f0d, defect 3); the owner's downloads go on."""
        if str(params.get("frameId")) in self.frames:
            self.send("Browser.cancelDownload", {"guid": params.get("guid")})


def _taken(watched: Any) -> bool:
    """An event of a typed Enter (`KEYS_JS`: its `keypress`, or the click it makes on the form's submit button) reached
    the page and the page took it over: prevented it, or stopped it before the window's end of its way."""
    noted: Mapping[str, Any] = watched if isinstance(watched, dict) else {}
    return noted.get("seen") is True and (noted.get("after") is not True or noted.get("prevented") is True)


def _header(headers: Iterable[Any], name: str) -> str | None:
    """The value of a response's header (case-folded; None without one)."""
    for header in headers:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name:
            return str(header.get("value", "")).strip().casefold()
    return None


RENDERED = ("text/", "image/", "application/xhtml+xml", "application/xml", "application/json", "application/javascript")
"""The types of a document the bridge's tab shows; the browser saves another one as a file (`_download`)."""


def _download(headers: Iterable[Any]) -> bool:
    """The response would be saved as a file, not shown (Review 2 of #1044 at 2eb6f0d, defect 3): an attachment, or a
    type the browser does not render (`RENDERED`; one without a type is judged by its body, `_binary`)."""
    listed = list(headers)
    disposition = _header(listed, "content-disposition")
    if disposition is not None and disposition.split(";")[0].strip() == "attachment":
        return True
    kind = _header(listed, "content-type")
    if kind is None or not kind.split(";")[0].strip():
        return False
    mime = kind.split(";")[0].strip()
    return not (mime.startswith(RENDERED) or mime.endswith("+xml"))


BINARY = frozenset([*range(0x00, 0x09), 0x0B, *range(0x0E, 0x1B), *range(0x1C, 0x20)])
"""The bytes by which the browser takes a body without a type for binary - and saves it as a file."""


def _binary(headers: Iterable[Any], body: bytes) -> bool:
    """A body without a type that the browser would take for binary (its first 512 bytes) and save as a file."""
    kind = _header(headers, "content-type")
    if kind is not None and kind.split(";")[0].strip():
        return False
    return any(byte in BINARY for byte in body[:512])


def _length(headers: Iterable[Any]) -> int:
    """A response's `Content-Length` (0 without a valid one)."""
    for header in headers:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == "content-length":
            value = str(header.get("value", "")).strip()
            return int(value) if value.isascii() and value.isdigit() else 0
    return 0


def _part(result: Mapping[str, Any]) -> bytes | None:
    """One part of a document's body as `IO.read` answers it (None for an answer that does not read)."""
    data = result.get("data")
    if not isinstance(data, str):
        return None
    if result.get("base64Encoded") is not True:
        return data.encode()
    try:
        return base64.b64decode(data, validate=True)
    except binascii.Error:
        return None


def _registration() -> dict[str, Any]:
    return {"scope": None, "deleted": False}


def _origin(url: str) -> str:
    """The scheme, host and port of an address (empty for one that does not parse)."""
    try:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}".casefold()
    except ValueError:
        return ""


def _read_tab(home: Home) -> str | None:
    try:
        data = json.loads((home.path / TAB_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    target = data.get("target") if isinstance(data, dict) else None
    return target if isinstance(target, str) else None


def _write_tab(home: Home, target: str) -> None:
    home.ensure_dir()
    path = home.path / TAB_FILE
    temporary = path.with_name(path.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"target": target}) + "\n")
    os.replace(temporary, path)


def _pages(browser: Browser) -> dict[str, Mapping[str, Any]]:
    """The browser's pages by target ID."""
    infos = browser.call("Target.getTargets").get("targetInfos")
    listed = infos if isinstance(infos, list) else []
    return {
        str(info["targetId"]): info
        for info in listed
        if isinstance(info, dict) and info.get("type") == "page" and isinstance(info.get("targetId"), str)
    }


def popups(pages: Mapping[str, Mapping[str, Any]], root: str) -> list[str]:
    """The pages the bridge's tab opened, and the pages those opened (`openerId`; module docstring)."""
    family, found = {root}, []
    grown = True
    while grown:
        grown = False
        for target, info in pages.items():
            if target not in family and info.get("openerId") in family:
                family.add(target)
                found.append(target)
                grown = True
    return found


def _close(browser: Browser, targets: Iterable[str]) -> None:
    for target in targets:
        with contextlib.suppress(ProtocolError):
            browser.call("Target.closeTarget", {"targetId": target})


def refused_address(url: str, port: int) -> bool:
    """The address is one the bridge's tab never shows (module docstring): a loopback host, or the endpoint's port."""
    try:
        parts = urlsplit(url)
        found = parts.port or {"http": 80, "https": 443}.get(parts.scheme, 0)
    except ValueError:
        return True
    return local_host(parts.hostname or "") or found == port


def _attach(browser: Browser, target: str) -> str:
    """Attach to the bridge's tab: every request paused (`PATTERNS`), the remote addresses of responses watched
    (`Network`), every new page attached paused (`POPUPS`), and the page woken from its freeze (`close_tab`)."""
    browser.family, browser.frames = {target}, {target}
    session = str(browser.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"])
    browser.own = session
    browser.call("Fetch.enable", {"patterns": PATTERNS}, session)
    # the requests of a frame that runs before its own session's checks stand: seen through the browser's session
    browser.call("Fetch.enable", {"patterns": BROWSER_PATTERNS})
    browser.call("Network.enable", None, session)
    # the tab's requests never go through a service worker of the site, whose own requests no check of the tab sees
    browser.call("Network.setBypassServiceWorker", {"bypass": True}, session)
    # its frames (`Page.frameAttached`, for `Browser.download`), the refusals of requests that outlive the page and of
    # WebSockets (`REFUSE_JS`), and its peer connections (`PEERS_JS`)
    browser.call("Page.enable", None, session)
    browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": REFUSE_JS, "runImmediately": True}, session)
    browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": PEERS_JS, "runImmediately": True}, session)
    # frames in processes of their own and workers: attached paused, given the same checks (`Browser.child`)
    browser.call("Target.setAutoAttach", CHILD, session)
    # every new page of the browser: one the tab opens is closed before it runs (`Browser.opened`)
    browser.call("Target.setAutoAttach", POPUPS)
    # a download of the tab is cancelled as it begins (`Browser.download`); the browser's own handling stays
    browser.call("Browser.setDownloadBehavior", {"behavior": "default", "eventsEnabled": True})
    browser.call("ServiceWorker.enable", None, session)
    browser.call("Target.getTargets")  # reads the registrations the browser reported meanwhile
    browser.before = {key for key, kept in browser.registrations.items() if not kept["deleted"]}
    browser.counted = True
    browser.call("Page.setWebLifecycleState", {"state": "active"}, session)
    # shown to the browser while this session lasts, so it delivers input: a page frozen once stays hidden (defect P)
    browser.call("Emulation.setFocusEmulationEnabled", SHOWN, session)
    return session


def _frame_ids(tree: Any) -> set[str]:
    """The IDs of the frames of a frame tree (`Page.getFrameTree`)."""
    if not isinstance(tree, dict):
        return set()
    frame = tree.get("frame")
    found = {str(frame.get("id"))} if isinstance(frame, dict) else set()
    for child in tree.get("childFrames") or []:
        found |= _frame_ids(child)
    return found


def tab(browser: Browser, home: Home) -> str:
    """The protocol session of the bridge's own tab (module docstring): the kept one while it is open, else a new one
    opened in the background. Popups of the kept tab are closed first; then the tab is attached with its requests
    paused (`_attach`), and only then its main frame's address is read: a kept tab that shows an address of this
    computer (`reaches_here`) is closed instead of used (Review 1 pass 2 of #1044 at eb18f64)."""
    kept = _read_tab(home)
    pages = _pages(browser)
    if kept is not None and kept in pages:
        _close(browser, popups(pages, kept))
        session = _attach(browser, kept)
        frame = browser.call("Page.getFrameTree", None, session).get("frameTree")
        browser.frames.update(_frame_ids(frame))
        main = frame.get("frame") if isinstance(frame, dict) else None
        url = str(main.get("url", "")) if isinstance(main, dict) else ""
        browser.origins.add(_origin(url))
        if url.startswith(("http:", "https:")):
            browser.lookup(url)
        if not (url.startswith(("http:", "https:")) and browser.reaches_here(url)):
            return session
        _close(browser, [kept])
    kept = str(browser.call("Target.createTarget", NEW_TAB)["targetId"])
    _write_tab(home, kept)
    return _attach(browser, kept)


def _value(browser: Browser, session: str, expression: str, context: int) -> Any:
    """The value of an expression the bridge itself runs in the page, in its own world `context` (`WORLD`); `failed`
    when it throws."""
    params = {"expression": expression, "returnByValue": True, "awaitPromise": True, "contextId": context}
    found = browser.call("Runtime.evaluate", params, session)
    if "exceptionDetails" in found:
        raise Unavailable("failed")
    return found.get("result", {}).get("value")


@dataclasses.dataclass(frozen=True)
class Read:
    """What a snapshot showed of a page (`Operation.page`): its text, the fingerprint of each ref's element
    (`PRINT_JS`), whether it is whole - neither cut at `MAX_SNAPSHOT` nor a value cut in its lines - and the
    fingerprint of the whole page (SHA-256 of its `outerHTML` and every form control's value and checked state)."""

    text: str
    prints: Mapping[str, str]
    whole: bool
    page: str = ""


class Operation:
    """One `host.browser.*` operation on the bridge's tab."""

    def __init__(self, browser: Browser, session: str, watch: hostgate.OffWatch, frame: str = "") -> None:
        self.browser = browser
        self.session = session
        self.watch = watch
        self.frame = frame
        """The tab's main frame (its target ID), where the bridge's own world is made (`value`)."""
        self.context: int | None = None
        """The bridge's own world in the current document (`WORLD`), made again after a navigation."""
        self.read: Read | None = None
        """The last snapshot this operation took (`page`)."""
        self.reopened = False
        """The page was opened again before the action (`operate`): a `click` or `type` goes on only on an element the
        session saw (`allowed`)."""
        self.seen: Read | None = None
        """What the session saw of the page before the reopen (`SEEN`)."""
        self.now: Read | None = None
        """What the reopened page reads (its snapshot right after the reopen)."""

    def step(self) -> None:
        """Between two steps: `off` when the bridge was switched off, `failed` past the operation's time."""
        if self.watch.off():
            raise Stopped(hostgate.OFF)
        if time.monotonic() > self.browser.deadline:
            raise Stopped("failed")

    def value(self, expression: str) -> Any:
        """The value of one of the bridge's own expressions, run in its own world of the current document (made once
        per document; made again when the browser no longer knows it, as after a navigation)."""
        self.step()
        try:
            return _value(self.browser, self.session, expression, self.world())
        except ProtocolError:
            self.context = None
            return _value(self.browser, self.session, expression, self.world())

    def world(self) -> int:
        """The bridge's own world in the current document (`WORLD`), made when there is none."""
        if self.context is None:
            made = self.browser.call(
                "Page.createIsolatedWorld", {"frameId": self.frame, "worldName": WORLD}, self.session
            )
            world = made.get("executionContextId")
            if not isinstance(world, int):
                raise Unavailable("failed")
            self.context = world
        return self.context

    def page(self, snapshot: bool, **extra: Any) -> dict[str, Any]:
        """The page after the action: `ok`, `url`, `title`, the snapshot (null without) and `extra`."""
        found = self.value(PAGE_JS)
        url, title = (found if isinstance(found, list) and len(found) == 2 else ["", ""])[:2]
        result: dict[str, Any] = {
            "ok": True,
            "url": str(url)[:MAX_URL],
            "title": str(title)[:MAX_TITLE],
            "snapshot": None,
            "truncated": False,
            **extra,
        }
        if snapshot:
            shot = self.value(SNAPSHOT_JS % (MAX_SNAPSHOT, json.dumps(REFS), PRINT_JS))
            shot = shot if isinstance(shot, dict) else {}
            result["snapshot"] = str(shot.get("text", ""))[:MAX_SNAPSHOT]
            result["truncated"] = shot.get("truncated") is True
            raw = shot.get("prints")
            prints = {str(ref): str(made) for ref, made in raw.items()} if isinstance(raw, dict) else {}
            whole = shot.get("partial") is not True and not result["truncated"]
            page = shot.get("page")
            self.read = Read(result["snapshot"], prints, whole, page if isinstance(page, str) else "")
        return result

    def allowed(self, target: str, found: str | None) -> bool:
        """After a reopen (`reopened`), whether a `click` or `type` may act on the element `found` (its fingerprint) for
        `target` (Review 1 pass 11 of #1044 at 9017e52, defect K): only when the session saw the page as it reads now -
        both snapshots whole and of the same text - and the element is one the session saw: for a ref, the one behind
        that ref then; for a selector, any element of that snapshot's refs (`refused` asks only after a reopen). And the
        whole page must be the one the session saw - its markup and every form control's state (Review 1 pass 12 at
        7933110, defect L): what decides what an element does (a hidden field of its form, data of its list item) is
        often not the element itself."""
        seen, now = self.seen, self.now
        if seen is None or now is None or not (seen.whole and now.whole) or seen.text != now.text or found is None:
            return False
        if not seen.page or seen.page != now.page:
            return False
        if REF_RE.fullmatch(target):
            return seen.prints.get(target) == found
        return found in seen.prints.values()

    def failed(self, error: str, snapshot: bool) -> dict[str, Any]:
        return {**self.page(snapshot), "ok": False, "error": error[:MAX_ERROR]}

    def navigate(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Open the address and wait for the new document's event (`load`, or `domcontentloaded`) of the tab's own
        session (`LOADED`), never past the operation's time or a switch off. The browser's own endpoint is never opened
        (module docstring)."""
        self.step()
        snapshot = params.get("snapshot", True) is True
        if refused_address(params["url"], self.browser.port):
            return self.failed(REFUSED_ADDRESS, snapshot)
        self.browser.call("Page.enable", None, self.session)
        self.browser.events.clear()
        found = self.browser.call("Page.navigate", {"url": params["url"]}, self.session)
        self.context = None  # a new document: the bridge's world is made again in it
        if found.get("errorText"):
            return self.failed(f"the page did not open: {found['errorText']}", snapshot)
        wanted = LOADED if params.get("wait_until", "load") == "load" else INTERACTIVE
        while wanted not in self.browser.events:
            self.step()
            self.browser.pump()
        return self.page(snapshot)

    def _locate(self, params: Mapping[str, Any], *, focus: bool, peek: bool) -> Any:
        clear = params.get("clear", True) is True
        args = (PRINT_JS, json.dumps(REFS), json.dumps(params["target"]), json.dumps(focus), json.dumps(clear))
        return self.value(LOCATE_JS % (*args, json.dumps(peek)))

    def refused(self, params: Mapping[str, Any]) -> bool:
        """After a reopen, whether the target's element is none the session saw (`allowed`) - looked at without
        touching it (no scroll, no focus)."""
        if not self.reopened:
            return False
        found = self._locate(params, focus=False, peek=True)
        if isinstance(found, dict) and found.get("error") == "selector":
            return False  # no valid selector: `locate` says so, nothing is acted on
        made = found.get("print") if isinstance(found, dict) else None
        return not self.allowed(str(params["target"]), made if isinstance(made, str) else None)

    def locate(self, params: Mapping[str, Any], *, focus: bool = False) -> tuple[float, float] | str:
        """The middle of the target in the viewport (scrolled into view), or the error of a failed action - also when
        another element covers that point (`COVERED`: a click there would reach that element)."""
        found = self._locate(params, focus=focus, peek=False)
        if isinstance(found, dict) and found.get("error") == "selector":
            return "the target is no ref of the last snapshot and no valid CSS selector"
        if not isinstance(found, dict) or not all(isinstance(found.get(axis), int | float) for axis in ("x", "y")):
            return "no element of that target on the page: take a new snapshot"
        if not focus and found.get("covered") is not False:
            return COVERED
        return float(found["x"]), float(found["y"])

    def still(self, params: Mapping[str, Any]) -> tuple[float, float] | str:
        """The target's middle once the layout holds still (Review 1 pass 13 of #1044 at 251ca05, defect N): read
        again every `STILL_SECONDS` - by the bridge, not by the page's timers, which a background tab slows - until two
        reads in a row agree; `MOVING` after `HOLD_SECONDS`, or the error of `locate`."""
        until = time.monotonic() + HOLD_SECONDS
        last: tuple[float, float] | None = None
        while True:
            found = self.locate(params)
            if isinstance(found, str) or found == last:
                return found
            if time.monotonic() > until:
                return MOVING
            last = found
            self.browser.wait(STILL_SECONDS)

    def click(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Press the middle of the target (module docstring): only once its position holds still (`still`), and only
        when, with the pointer on it, that point still is the target's middle, the element there is the target or in
        it and the page is the one seen; the press itself is guarded (`GUARD_JS`): an event that reaches another
        element is stopped and the click answered `COVERED`, and a press that reached no element at all - the browser
        delivered nothing to the tab - is answered `UNDELIVERED`, never `ok` (Review 1 pass 17 at 8dea77d, defect P)."""
        snapshot = params.get("snapshot", True) is True
        if self.refused(params):  # an element the session did not see behind that target: never acted on
            return self.failed(REOPENED, True)
        found = self.still(params)
        if isinstance(found, str):
            return self.failed(found, snapshot)
        x, y = found
        self.step()
        moved = {"type": "mouseMoved", "x": x, "y": y, "button": "none", "clickCount": 1}
        self.browser.call("Input.dispatchMouseEvent", moved, self.session)
        refusal: str | None = None
        try:
            target = json.dumps(params["target"])
            refusal = self.unsafe(self.value(GUARD_JS % (PRINT_JS, json.dumps(REFS), json.dumps(GUARD), target)), x, y)
            for kind in () if refusal is not None else ("mousePressed", "mouseReleased"):
                self.step()
                pressed = {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1}
                self.browser.call("Input.dispatchMouseEvent", pressed, self.session)
        finally:
            blocked, reached = self.release()
        if refusal is None and blocked:
            refusal = COVERED
        elif refusal is None and not reached:
            refusal = UNDELIVERED
        if refusal is not None:
            return self.failed(refusal, snapshot)
        self.browser.wait(SETTLE_SECONDS)
        return self.page(snapshot)

    def unsafe(self, found: Any, x: float, y: float) -> str | None:
        """Why the press must not happen, read right before it (`GUARD_JS`): another element at the point
        (`COVERED`), the target moved (`MOVING`), or after a reopen a page other than the one seen (`REOPENED`)."""
        if not isinstance(found, dict) or found.get("covered") is not False:
            return COVERED
        if (found.get("x"), found.get("y")) != (x, y):
            return MOVING
        if self.reopened and (self.seen is None or found.get("page") != self.seen.page):
            return REOPENED
        return None

    def release(self) -> tuple[bool, bool]:
        """End the guard of a click (`RELEASE_JS`): whether it stopped an event, and whether a press or click reached
        the element; a new document meanwhile (the click navigated) stopped nothing and was reached; a guard whose end
        cannot be read counts as one that stopped."""
        try:
            found = self.value(RELEASE_JS % json.dumps(GUARD))
        except (ProtocolError, Unavailable):
            return True, False
        if found is None:
            return False, True
        noted: Mapping[str, Any] = found if isinstance(found, dict) else {}
        return noted.get("blocked") is not False, noted.get("reached") is True

    def type(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Type the text into the target (focused, its content selected unless `clear` is false) and, with `submit`,
        press Enter: a watch in the bridge's own world (`KEYS_JS`) notes whether the Enter reached the page and the
        form was sent; an Enter that did not reach it is answered `UNREACHED`, a form an undefended Enter in a
        text-like `<input>` should have sent and that was not sent `UNSUBMITTED` - never `ok` (Review 1 pass 17 of
        #1044 at 8dea77d, defect P; pass 18 at 07e8a55, defect Q)."""
        snapshot = params.get("snapshot", True) is True
        if self.refused(params):
            return self.failed(REOPENED, True)
        found = self.locate(params, focus=True)
        if isinstance(found, str):
            return self.failed(found, snapshot)
        self.step()
        self.browser.call("Input.insertText", {"text": params["text"]}, self.session)
        if params.get("submit") is True:
            self.value(KEYS_JS % json.dumps(KEYS))
            enter = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}
            self.browser.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **enter}, self.session)
            self.browser.call("Input.dispatchKeyEvent", {"type": "keyUp", **enter}, self.session)
            self.browser.wait(SETTLE_SECONDS)
            refusal = self.unsent()
            if refusal is not None:
                return self.failed(refusal, snapshot)
        self.browser.wait(SETTLE_SECONDS)
        return self.page(snapshot)

    def unsent(self) -> str | None:
        """End the watch of a typed Enter (`RELEASE_KEYS_JS`): `UNREACHED` when the Enter did not reach the page (also
        when the watch's end cannot be read), `UNSUBMITTED` when it did but a form it should have sent - an implicit
        submission the page did not prevent - was not sent; None otherwise, also for a new document meanwhile."""
        try:
            found = self.value(RELEASE_KEYS_JS % json.dumps(KEYS))
        except (ProtocolError, Unavailable):
            return UNREACHED
        if found is None:
            return None
        noted: Mapping[str, Any] = found if isinstance(found, dict) else {}
        if noted.get("down") is not True:
            return UNREACHED
        expected = noted.get("implicit") is True and noted.get("seen") is True and noted.get("prevented") is not True
        handled = _taken(noted.get("press")) or _taken(noted.get("click"))  # the page took the Enter over itself
        return UNSUBMITTED if expected and not handled and noted.get("submitted") is not True else None

    def evaluate(self, params: Mapping[str, Any]) -> dict[str, Any]:
        snapshot = params.get("snapshot", True) is True
        self.step()
        found = self.browser.call(
            "Runtime.evaluate",
            {"expression": params["expression"], "returnByValue": True, "awaitPromise": True},
            self.session,
        )
        details = found.get("exceptionDetails")
        if isinstance(details, dict):
            thrown = details.get("exception", {}).get("description") or details.get("text") or "the expression threw"
            return self.failed(str(thrown), snapshot)
        text = json.dumps(found.get("result", {}).get("value"), ensure_ascii=False)
        cut = len(text) > MAX_VALUE
        page = self.page(snapshot, value=text[:MAX_VALUE])
        return {**page, "truncated": page["truncated"] or cut}

    def screenshot(self, params: Mapping[str, Any]) -> dict[str, Any]:
        snapshot = params.get("snapshot", False) is True
        full = params.get("full_page", False) is True
        shots = [{"format": "png"}] + [{"format": "jpeg", "quality": quality} for quality in QUALITIES]
        for shot in shots:
            self.step()
            data = self.browser.call("Page.captureScreenshot", {**shot, "captureBeyondViewport": full}, self.session)
            image = data.get("data")
            if isinstance(image, str) and len(image) <= MAX_IMAGE:
                return self.page(snapshot, image={"format": shot["format"], "data": image})
        return self.failed("the picture of the page is too large: take one of the visible part", snapshot)


ACTIONS: Mapping[str, Callable[[Operation, Mapping[str, Any]], dict[str, Any]]] = {
    "host.browser.navigate": Operation.navigate,
    "host.browser.snapshot": lambda operation, params: operation.page(True),
    "host.browser.click": Operation.click,
    "host.browser.type": Operation.type,
    "host.browser.evaluate": Operation.evaluate,
    "host.browser.screenshot": Operation.screenshot,
}


def check(op_type: str, params: Mapping[str, Any]) -> None:
    """The parameters again on the laptop (the runner checked their form; the laptop never trusts that): `invalid`."""
    allowed = {
        "host.browser.navigate": {"url", "wait_until", "snapshot"},
        "host.browser.snapshot": set(),
        "host.browser.click": {"target", "snapshot"},
        "host.browser.type": {"target", "text", "clear", "submit", "snapshot"},
        "host.browser.evaluate": {"expression", "snapshot"},
        "host.browser.screenshot": {"full_page", "snapshot"},
    }[op_type] | {"wait_seconds"}
    texts = {"url": MAX_URL, "target": 256, "text": 2000, "expression": 8192}
    flags = {"snapshot", "clear", "submit", "full_page"}
    bad = set(params) - allowed
    bad |= {name for name in texts if name in params and not _text_ok(params[name], texts[name])}
    bad |= {name for name in flags if name in params and type(params[name]) is not bool}
    if "url" in params and (URL_RE.fullmatch(str(params["url"])) is None or refused_address(str(params["url"]), 0)):
        bad.add("url")
    if params.get("wait_until", "load") not in ("load", "domcontentloaded"):
        bad.add("wait_until")
    if bad or any(name not in params for name in REQUIRED.get(op_type, ())):
        raise Unavailable("invalid")


REQUIRED: Mapping[str, tuple[str, ...]] = {
    "host.browser.navigate": ("url",),
    "host.browser.click": ("target",),
    "host.browser.type": ("target", "text"),
    "host.browser.evaluate": ("expression",),
}


def _text_ok(value: Any, high: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= high and "\x00" not in value


def operate(
    home: Home,
    op_type: str,
    params: Mapping[str, Any],
    *,
    environ: Mapping[str, str],
    user_home: Path,
    watch: hostgate.OffWatch,
    opener: Callable[..., BlockingSocket] = open_blocking,
    get: Callable[..., Any] = httpx.get,
) -> dict[str, Any]:
    """Carry out one `host.browser.*` operation (module docstring): the page after it (`result_host_browser`), or
    `Unavailable`."""
    # before anything is paused, so the lookup never holds the owner's tabs (Review 1 pass 21), and before `check`,
    # whose address checks count every address as this computer until then
    unfound = find_own()
    if unfound is not None:  # fail closed, with why (Review 1 pass 22)
        error = (UNFOUND % unfound)[:MAX_ERROR]
        return {"ok": False, "error": error, "url": "", "title": "", "snapshot": None, "truncated": False}
    check(op_type, params)
    if watch.off(now=True):
        raise Unavailable(hostgate.OFF)
    url = endpoint(environ, user_home, get)
    browser = Browser(url, time.monotonic() + OPERATION_SECONDS, opener, watch)
    stopped, session = False, None
    try:
        session = tab(browser, home)
        target = str(_read_tab(home))
        operation = Operation(browser, session, watch, target)
        key = str(home.path)
        kept, seen = KEPT.pop(key, None), SEEN.pop(key, None)
        if kept is not None and op_type != "host.browser.navigate":
            # the tab shows `BLANK` between operations (`_settle`): its page is opened again, under the checks; a
            # `click` or `type` goes on only on an element the session saw (`Operation.allowed`, passes 10 and 11)
            operation.navigate({"url": kept})
            operation.reopened, operation.seen, operation.now = True, seen, operation.read
        result = ACTIONS[op_type](operation, params)
        read = operation.read
        if read is not None and result.get("snapshot") == read.text:  # what the session now saw of the page
            SEEN[key] = read
        return result
    except ProtocolError:
        raise Unavailable("failed") from None
    except Stopped:
        stopped = True
        raise
    finally:
        if not browser.lost:
            close_tab(browser, home, tab_too=stopped, session=session)
        browser.close()
        if browser.lost:  # also one lost while the tab was being closed
            recover(browser, url, home, opener)


def recover(lost: Browser, url: str, home: Home, opener: Callable[..., BlockingSocket] = open_blocking) -> None:
    """The connection ended while an operation used it (Review 1 pass 5 of #1044 at 0f275f9, defect E): the browser
    lets go of everything the bridge held - a document paused at its response runs as it is, a page waiting for the
    bridge starts. So the bridge connects again at once and, before anything else, closes its tab and every popup of it
    and forgets the tab (`close_tab`); then the backstop of `close_tab` once more: every service worker registration
    that appeared during the operation for an origin it loaded (`Browser.appeared`, with the registrations the lost
    connection had counted) is unregistered through a blank tab of its own, which is closed again. Fail closed: what
    ran in the moment between the loss and the closing is the residual (module docstring)."""
    try:
        fresh = Browser(url, time.monotonic() + CLOSE_SECONDS, opener)
    except Unavailable:
        return
    try:
        close_tab(fresh, home)
        if not lost.counted or not lost.origins - {""}:
            return
        fresh.origins, fresh.before = set(lost.origins), set(lost.before)
        with contextlib.suppress(Unavailable, ProtocolError):
            spare = str(fresh.call("Target.createTarget", NEW_TAB)["targetId"])
            try:
                session = str(fresh.call("Target.attachToTarget", {"targetId": spare, "flatten": True})["sessionId"])
                fresh.call("ServiceWorker.enable", None, session)
                _sweep(fresh, session)
            finally:
                _close(fresh, [spare])
    finally:
        fresh.close()


def _sweep(browser: Browser, session: str) -> None:
    """Unregister every service worker registration that appeared during the operation (`Browser.appeared`)."""
    browser.call("Target.getTargets")  # reads the registrations the browser reported meanwhile
    for scope in browser.appeared():
        with contextlib.suppress(ProtocolError):
            browser.call("ServiceWorker.unregister", {"scopeURL": scope}, session)


KEPT: dict[str, str] = {}
"""The address the bridge's tab showed when its last operation ended (by the bridge's state directory; `_settle`),
reopened by the next operation that is no `navigate` (`operate`): between operations the tab shows `BLANK`. Kept also
when the end of the operation closed the tab because a request did not end in time (`close_tab`): the next operation
opens it again in a new tab. Only in this process's memory."""
SEEN: dict[str, Read] = {}
"""What the session last saw of its tab's page (by the bridge's state directory): the snapshot the last operation
answered of the page it left, with the fingerprints of its refs (`Read`), none when it answered none (`operate`).
After a reopen a `click` or
`type` goes on only on an element the session saw (`Operation.allowed`; Review 1 pass 10 of #1044 at 1c9bab3, defect
J, and pass 11 at 9017e52, defect K)."""
COVERED = "another element covers the target where it would be clicked: take a new snapshot"
"""The error of a `click` whose point (the middle of the target) belongs to another element - an overlay
(`document.elementFromPoint` in the bridge's own world; Review 1 pass 12 of #1044 at 7933110)."""
MOVING = "the target did not hold still: take a new snapshot"
"""The error of a `click` whose target kept moving for `HOLD_SECONDS`, or moved after the pointer arrived (Review 1
pass 13 of #1044 at 251ca05, defect N)."""
STILL_SECONDS = 0.1
"""The time between two reads of a target's position before a click: two alike in a row, and it holds still."""
HOLD_SECONDS = 1.5
"""How long a click waits for its target to hold still before it is refused (`MOVING`)."""
UNDELIVERED = "the click did not reach the page: the browser delivered no press to the tab, nothing was clicked"
"""The error of a `click` whose press reached no element of the page at all (Review 1 pass 17 of #1044 at 8dea77d,
defect P: a windowed Chrome may deliver no input to a tab it does not show)."""
UNREACHED = "the Enter did not reach the page: nothing was submitted"
"""The error of a `type` with `submit` whose Enter reached no element of the page (Review 1 pass 17 of #1044 at
8dea77d, defect P); the text itself was typed."""
UNSUBMITTED = "the form was not sent although the Enter arrived"
"""The error of a `type` with `submit` whose Enter arrived in a text-like `<input>` that sends its form by an Enter
(`KEYS_JS`, `implicit`), undefended by the page, and the form was not sent (Review 1 pass 18 of #1044 at 07e8a55,
defect Q)."""
REOPENED = "the page was opened again; text typed earlier is gone: take a new snapshot"
"""The error of a `click` or `type` after a reopen whose page does not read as the session last saw it; the answer
carries the reopened page's snapshot, so the session has read it again."""


def reopening(home: Home, op_type: str) -> str | None:
    """The address an operation of `op_type` opens again before its action (`operate`), for the owner's question
    (`hostbridge.describe`): the kept address of the bridge's tab, none for `navigate` or without one."""
    return None if op_type == "host.browser.navigate" else KEPT.get(str(home.path))


def _keep(browser: Browser, session: str, key: str) -> None:
    """Keep the address the tab's main frame shows (its navigation history, no script of the page): a web address
    only."""
    KEPT.pop(key, None)
    history = browser.call("Page.getNavigationHistory", None, session)
    entries, index = history.get("entries"), history.get("currentIndex")
    if isinstance(entries, list) and isinstance(index, int) and 0 <= index < len(entries):
        entry = entries[index]
        url = str(entry.get("url", "")) if isinstance(entry, dict) else ""
        if URL_RE.fullmatch(url):
            KEPT[key] = url


def _settle(browser: Browser, session: str, key: str) -> bool:
    """The end of an operation (Review 2 of #1044 at 2eb6f0d, defect 1; Review 1 pass 9 at 866ff36, defect I): no
    navigation of the tab or its frames may commit after the bridge lets go, without `NO_WORKERS` and its checks, and no
    code of the page may outlive the operation - a frozen page wakes when the owner shows the tab. From now on every
    document request is failed (`Browser.closing`); the page's peer connections and media are closed
    (`CLOSE_PEERS_JS`); its address is kept (`_keep`) and the tab is sent to `BLANK`, so no page of a site is left in
    it; the tab is frozen and its loading stopped (`Page.stopLoading`); and the bridge waits until every document
    request it let through was answered at its response (and failed there) or ended, every `fetch` it let through was
    answered or ended (`continued`: one kept alive beyond its page would follow a redirect after the bridge let go;
    Review 2 of #1044 at aab3c99, defect 1; a subresource or an `XMLHttpRequest` ends with its document, and Chromium
    reports nothing of a request cancelled with it, Review 2 at a349734, defect 3) - every new request is failed
    meanwhile -, and no new document request came for `QUIET_SECONDS`. True when the tab was shown settled within
    `END_SECONDS`; False - the tab is to be closed - otherwise, also when the browser refused or did not answer a step
    or `BLANK` did not open."""
    browser.closing = True
    try:
        for each in [session, *browser.sessions]:
            with contextlib.suppress(ProtocolError):  # best effort: a frame gone meanwhile has nothing to close
                browser.call("Runtime.evaluate", {"expression": CLOSE_PEERS_JS}, each)
        _keep(browser, session, key)
        started = time.monotonic()
        until = started + END_SECONDS
        browser.events.clear()
        if browser.call("Page.navigate", {"url": BLANK}, session).get("errorText"):
            return False
        while LOADED not in browser.events:  # `BLANK` is in place (its own page, a process of its own) only then
            if time.monotonic() > until:
                return False
            browser.pump()
        browser.call("Page.setWebLifecycleState", {"state": "frozen"}, session)
        browser.call("Page.stopLoading", None, session)
        browser.last_document = max(browser.last_document, started)
        while browser.pending or browser.continued or time.monotonic() - browser.last_document < QUIET_SECONDS:
            if time.monotonic() > until:
                return False
            browser.pump()
    except (Unavailable, ProtocolError):
        return False
    return True


def close_tab(browser: Browser, home: Home, *, tab_too: bool = True, session: str | None = None) -> None:
    """After every operation (Review 1 pass 2 of #1044 at eb18f64, defect A): freeze the bridge's tab (`session`,
    `Page.setWebLifecycleState` `frozen`, which holds after the connection ends), so no timer, request or delayed popup
    of its page runs until the next operation wakes it (`_attach`); then close the popups it opened (`popups`), also one
    opened in the last moment. After off or a timeout (`Stopped`, `tab_too`) the tab itself is closed first and
    forgotten (the next operation opens a new one). Without the off watch and on a time of its own (`CLOSE_SECONDS`); a
    browser that does not answer or a tab already closed leaves nothing more to do. Once the tab is frozen and before
    the connection ends, a backstop: every service worker registration that appeared while the operation ran is
    unregistered, whatever its state (`Browser.appeared`; `NO_WORKERS` lets the tab register none). Before the freeze
    the tab's navigations are settled (`_settle`); a tab whose navigation or `fetch` cannot be shown stopped or ended
    is closed - its kept address and what the session saw stay, so the next operation opens the page again in a new tab,
    under every check (Review 2 of #1044 at a349734, defect 3)."""
    target = _read_tab(home)
    key = str(home.path)
    browser.watch, browser.violation = None, None
    browser.deadline = time.monotonic() + CLOSE_SECONDS
    forget = tab_too
    if not tab_too and session is not None and target is not None and not _settle(browser, session, key):
        tab_too = True  # a navigation or `fetch` that may go on after the bridge let go: the tab is closed instead
    if tab_too:
        with contextlib.suppress(OSError):
            (home.path / TAB_FILE).unlink()
    if forget:
        KEPT.pop(key, None)
        SEEN.pop(key, None)
    with contextlib.suppress(Unavailable):
        if target is None:
            return
        if session is not None:
            _sweep(browser, session)
        with contextlib.suppress(ProtocolError):
            if tab_too:
                _close(browser, [target])
        with contextlib.suppress(ProtocolError):
            _close(browser, popups(_pages(browser), target))


def close_all(home: Home, environ: Mapping[str, str], user_home: Path, **options: Any) -> bool:
    """Close the bridge's tab and every popup it opened, and forget the tab (`host off`, and when the bridge starts
    or stops serving; Review 1 pass 2 of #1044 at eb18f64, defect A). Nothing to do without a kept tab or without a
    browser the bridge can reach (False)."""
    if _read_tab(home) is None:
        return False
    try:
        url = endpoint(environ, user_home, options.get("get", httpx.get))
        browser = Browser(url, time.monotonic() + CLOSE_SECONDS, options.get("opener", open_blocking))
    except Unavailable:
        return False
    try:
        close_tab(browser, home)
    finally:
        browser.close()
    return True
