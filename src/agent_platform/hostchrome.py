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

**Its own tab.** The bridge works in a tab of its own, opened on first use in the background and kept in `TAB_FILE`
(the agent tool's state directory); the owner's other tabs are never driven or read. The tab has the owner's
sign-ins (one profile), which is the purpose: a signed-in browser acts as the owner (the owner's confirmation per
operation is the gate, ADR-904 section 4).

**What it never reads.** The bridge uses only the protocol's `Target`, `Page`, `Runtime`, `Input`, `Fetch`,
`Network`, `ServiceWorker` and `Storage` domains - `Network` only for the remote address of a response and the address
of a WebSocket and to bypass a site's service workers (`event`; its events also carry headers, which the bridge reads
past and keeps nothing of), `ServiceWorker` for the registrations the operation made, `Storage` only to clear the
service workers of an origin where the operation registered one - never a call that reads cookies or other data, and
never the password store.

**Never this computer (Review 1 of #1044 at c68142f, defect 1; pass 2 at eb18f64, defect B).** A page at the developer
endpoint's own origin may open a WebSocket to it and read every cookie (also `HttpOnly`) and every tab, and a page of
this computer is the owner's local services. So the bridge never lets its tab reach this computer: `check` refuses a
`navigate` to a host of this computer (`local_host`: `localhost`, loopback, unspecified, link-local and this computer's
own addresses, in every spelling Chrome accepts), `Operation.navigate` refuses the endpoint's port on any host, and
while an operation runs every request of the tab is paused (`PATTERNS`) and continued only when it does not reach this
computer (`Browser.reaches_here`: the endpoint's port, a host of this computer, or a name that resolves - as the
browser resolves it, through the system - to an address of this computer or not at all are failed with
`Fetch.failRequest`), so a redirect, a `location` set by `evaluate`, a `fetch`, a frame or a DNS name of this computer
cannot reach it. A response that arrives from an address of this computer all the same (a name the browser resolved
otherwise, `Network.responseReceived`'s `remoteIPAddress`) or a WebSocket to this computer (`Network.webSocketCreated`,
which `Fetch` does not pause) ends the operation and closes the tab (`violation`); such a request may have reached the
service once. A tab found at such an address before an operation is closed (`tab`, after its requests are paused). A
WebSocket of a page of another origin to the endpoint is refused by Chrome's own origin check. Every popup the tab
opened (`openerId`, `popups`) is closed after each operation and with the tab, and `evaluate` runs without a user
gesture. The connections to the endpoint never use a proxy (`trust_env=False`, `proxy=None`, defect 3).

**Nothing runs between operations (pass 2 at eb18f64, defect A).** After every operation the tab is frozen
(`Page.setWebLifecycleState`, which holds after the connection ends): no timer, request or delayed popup of its page
runs until the next operation wakes it - code an earlier operation started resumes only while a later operation,
confirmed by the owner, runs, and its popups are closed with that operation. `host off` and the bridge's start and end
close the tab and its popups (`close_all`).

**No workers of its own (pass 3 at d485508, defect C).** Shared and service workers live outside the tab's page, its
paused requests and its freeze. So while an operation runs every shared or service worker that starts in the browser is
attached paused before it runs a line and closed (`Browser.watch_workers`, `Browser.worker`); the service worker
registrations the operation made - a version of theirs was paused, none was ever in use - are removed after it, their
paused workers with them (`Browser.started`, `ServiceWorker.unregister` and `Storage.clearDataForOrigin` with
`service_workers`: a paused installing worker keeps its registration and would run once the connection ends, so the
origin's service workers are cleared - also one of the owner's for that origin, which the site registers again on its
next visit); never a registration where the operation registered none; and the tab's requests bypass the
site's existing service workers (`Network.setBypassServiceWorker`), whose own requests no check of the tab sees. A
worker of the owner that starts in another tab during an operation is closed as well (it starts again when needed).

**What `evaluate` reads.** It runs the session's expression as the page's own script: it reads what the page's script
reads (cookies without `HttpOnly`, the values of its fields), nothing more; the snapshot never shows the value of a
password field. That residual is the owner's to weigh in the question, which shows the whole expression.

**Bounds.** One operation takes at most `OPERATION_SECONDS`, one protocol call at most `CALL_SECONDS`; a snapshot keeps
`MAX_SNAPSHOT` characters, an evaluated value `MAX_VALUE`, a picture `MAX_IMAGE` characters of base64 (the JPEG of
lower quality first, then `ok: false`), so the sealed answer fits `hostbridge.MAX_ANSWER_BYTES`.

**Off and time.** The off switch is looked at every `STEP` while the bridge waits for the browser's answer to a call
(`Browser.call`), not only between calls, so a call that never ends (an expression whose promise never settles) is
ended within a `STEP` of the owner's `host off` and answered `off`. When an operation ends by off or by its time
(`Stopped`), the bridge closes its own tab (`Target.closeTarget`), so nothing the operation started in the page - a
timer, a pending request - keeps running; the next operation opens a new tab (Review 1 of #1044 at ff31704, defect 1).
"""

from __future__ import annotations

import contextlib
import inspect
import ipaddress
import json
import os
import re
import socket
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from agent_platform import hostgate
from agent_platform.state import Home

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
"""Bytes of one protocol message the bridge reads (a full-page picture of a long page)."""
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
NO_PROXY: dict[str, Any] = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}
"""The connection to the endpoint never goes through a proxy of the environment (websockets 15 and later read one)."""
FAILED_REQUEST = 1_000_000_000
"""The first ID of the bridge's own answers to `Fetch.requestPaused` (apart from the IDs of its calls)."""

SNAPSHOT_JS = r"""(() => {
  const MAX = %d, KEY = %s;
  const refs = new Map(); window[KEY] = refs;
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
      if (ACT.has(r)) { count += 1; const ref = 'e' + count; refs.set(ref, el); line += ' [ref=' + ref + ']'; }
      if (el.disabled) line += ' [disabled]';
      if (el.checked) line += ' [checked]';
      if (el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'password') line += ' [password]';
      else if (['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) && el.value)
        line += ' [value=' + JSON.stringify(clean(el.value)) + ']';
      add(line);
      if (ACT.has(r) || r === 'img' || r === 'heading') return;
    } else if (shown(el)) {
      const own = Array.from(el.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ');
      if (clean(own)) add('- text: ' + JSON.stringify(clean(own)));
    }
    for (const child of el.children) walk(child);
  };
  if (document.body) walk(document.body);
  return {text: out.join('\n'), truncated: cut};
})()"""
LOCATE_JS = r"""((target, focus, clear) => {
  let el = null;
  if (/^e[1-9][0-9]{0,5}$/.test(target)) { const refs = window[%s]; el = refs ? refs.get(target) || null : null;
    if (el && !el.isConnected) el = null; }
  else { try { el = document.querySelector(target); } catch (error) { return {error: 'selector'}; } }
  if (!el) return null;
  el.scrollIntoView({block: 'center', inline: 'center'});
  if (focus) { el.focus(); if (clear) { if (typeof el.select === 'function') el.select();
    else window.getSelection().selectAllChildren(el); } }
  const r = el.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
})(%s, %s, %s)"""
PAGE_JS = "[String(location.href), String(document.title)]"
LOADED, INTERACTIVE = "Page.loadEventFired", "Page.domContentEventFired"
"""The events of the tab's new document that end a `navigate` (`wait_until` `load` or `domcontentloaded`)."""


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
_own: dict[str, Any] = {"at": -OWN_SECONDS, "found": frozenset()}


def own_addresses() -> frozenset[str]:
    """This computer's own addresses (best effort, kept `OWN_SECONDS`): those its name resolves to and those it would
    send from towards the internet (IPv4 and IPv6, no packet is sent)."""
    if time.monotonic() - _own["at"] < OWN_SECONDS:
        return frozenset(_own["found"])
    found: set[str] = set()
    with contextlib.suppress(OSError):
        for name in {socket.gethostname(), socket.getfqdn()}:
            found.update(str(info[4][0]) for info in socket.getaddrinfo(name, None))
    for family, target in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        with contextlib.suppress(OSError), socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((target, 9))
            found.add(str(probe.getsockname()[0]))
    _own.update(at=time.monotonic(), found=frozenset(address.split("%")[0] for address in found))
    return frozenset(_own["found"])


def local_address(text: str) -> bool:
    """The address is this computer (module docstring): loopback, unspecified, link-local, an IPv4 address mapped into
    IPv6 that is one of those, or one of `own_addresses`; an address that does not parse counts as this computer."""
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(text.strip("[]").split("%")[0])
    except ValueError:
        return True
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified or address.is_link_local or str(address) in own_addresses()


def resolve(host: str) -> list[str]:
    """The addresses `host` resolves to on this computer, as the browser resolves it (the system's resolver); none when
    it does not resolve."""
    try:
        return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None)})
    except (OSError, UnicodeError):
        return []


EXEMPT: frozenset[tuple[str, int]] = frozenset()
"""Addresses and ports of this computer the bridge may reach after all: none (the real-browser tests name the local
server of their test pages here)."""
PATTERNS = [{"urlPattern": "*", "requestStage": "Request"}]
"""Every request of the bridge's tab is paused while an operation runs and continued only when it does not reach this
computer (`Browser.reaches_here`)."""
WORKERS = ("shared_worker", "service_worker")
WORKER_FILTER = [{"type": "shared_worker"}, {"type": "service_worker"}, {"exclude": True}]
"""The targets the bridge watches while an operation runs (`Browser.watch_workers`): shared and service workers, which
live outside the tab's page and so outside its paused requests and its freeze."""
LIVE = ("activating", "activated")
"""The states of a service worker version that was ever in use: its registration is the owner's, never unregistered."""


class Browser:
    """One connection to the browser's developer protocol for one operation (`operate`); calls with a deadline and the
    off watch (`watch`, looked at every `STEP` while a call waits), the page events of its session collected for
    `loaded`."""

    def __init__(
        self,
        url: str,
        deadline: float,
        opener: Callable[..., ClientConnection] = connect,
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
        self.resolved: dict[str, list[str]] = {}
        self.closed: dict[str, str] = {}
        """The workers that started while the operation ran, closed before they ran a line (`event`): target ID to
        script address."""
        self.waiting: list[str] = []
        """The service workers among them, still paused until the operation's registrations are gone (`close_tab`)."""
        self.registrations: dict[str, dict[str, Any]] = {}
        """Service worker registrations as the browser reports them (`ServiceWorker` events): scope, deleted, and the
        script addresses, targets and states of their versions."""
        self.port = urlsplit(url).port or 0
        self.stack = contextlib.ExitStack()
        try:
            self.socket = self.stack.enter_context(
                opener(url, open_timeout=5.0, max_size=MAX_MESSAGE, origin=None, **NO_PROXY)
            )
        except (OSError, WebSocketException, TimeoutError):
            raise Unavailable("no_browser") from None

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.stack.close()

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
                left = until - time.monotonic()
                if left <= 0:
                    raise Stopped("failed")
                try:
                    raw = self.socket.recv(timeout=min(STEP, left))
                except TimeoutError:
                    continue
                found = json.loads(raw)
                if not isinstance(found, dict):
                    continue
                if found.get("id") == self.counter:
                    break
                self.event(found)
        except (OSError, WebSocketException, ValueError):
            raise Unavailable("failed") from None
        error = found.get("error")
        if isinstance(error, dict):
            raise ProtocolError(str(error.get("message", "error"))[:MAX_ERROR])
        result = found.get("result")
        return result if isinstance(result, dict) else {}

    def send(self, method: str, params: Mapping[str, Any], session: str | None = None) -> None:
        """A call whose answer the bridge does not wait for (its ID apart from those of `call`)."""
        self.answered += 1
        message: dict[str, Any] = {"id": self.answered, "method": method, "params": dict(params)}
        if session is not None:
            message["sessionId"] = session
        self.socket.send(json.dumps(message))

    def watch_workers(self) -> None:
        """While the operation runs, every shared or service worker that starts in the browser is attached paused before
        it runs a line (`WORKER_FILTER`, Review 1 pass 3 of #1044 at d485508, defect C); `worker` closes it."""
        self.call(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True, "filter": WORKER_FILTER},
        )

    def worker(self, params: Mapping[str, Any]) -> None:
        """A shared or service worker attached by `watch_workers`: one that starts while the operation runs (paused,
        `waitingForDebugger`) is closed before it runs - such a worker would live outside the tab's paused requests and
        its freeze; one that ran before (the owner's) is let go of at once. Other targets are left alone."""
        raw = params.get("targetInfo")
        info: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        if info.get("type") not in WORKERS:
            return
        if params.get("waitingForDebugger") is True:
            self.closed[str(info.get("targetId"))] = str(info.get("url"))[:MAX_URL]
            if info.get("type") == "service_worker":
                # kept paused until its registration is gone (`close_tab`): a service worker closed first is started
                # again by the browser for its registration once the operation's connection ends
                self.waiting.append(str(info.get("targetId")))
            else:
                self.send("Target.closeTarget", {"targetId": info.get("targetId")})
        else:
            self.send("Target.detachFromTarget", {"sessionId": params.get("sessionId")})

    def service_worker(self, params: Mapping[str, Any]) -> None:
        """Keep what the browser reports of service worker registrations and their versions (`registrations`)."""
        for registration in params.get("registrations") or []:
            if isinstance(registration, dict):
                kept = self.registrations.setdefault(str(registration.get("registrationId")), _registration())
                kept.update(scope=registration.get("scopeURL"), deleted=registration.get("isDeleted") is True)
        for version in params.get("versions") or []:
            if isinstance(version, dict):
                kept = self.registrations.setdefault(str(version.get("registrationId")), _registration())
                kept["scripts"].add(str(version.get("scriptURL")))
                kept["targets"].add(str(version.get("targetId")))
                kept["states"].add(str(version.get("status")))

    def started(self) -> list[str]:
        """The service worker registrations the operation made (module docstring), by ID: a version of theirs was
        paused before it ran (`closed`), and none was ever in use (`LIVE`) - never one of the owner's."""
        closed = set(self.closed) | set(self.closed.values())
        return sorted(
            key
            for key, kept in self.registrations.items()
            if isinstance(kept.get("scope"), str)
            and not kept["deleted"]
            and (kept["scripts"] | kept["targets"]) & closed
            and not kept["states"] & set(LIVE)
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
        if host not in self.resolved:
            self.resolved[host] = resolve(host)
        addresses = self.resolved[host]
        return not addresses or any(local_address(a) and (a, port) not in EXEMPT for a in addresses)

    def pump(self) -> None:
        """Read what the browser sends within one `STEP` (its events, kept in `events`); `failed` when the connection
        ends."""
        try:
            found = json.loads(self.socket.recv(timeout=STEP))
            if isinstance(found, dict):
                self.event(found)
        except TimeoutError:
            return
        except (OSError, WebSocketException, ValueError):
            raise Unavailable("failed") from None

    def event(self, found: Mapping[str, Any]) -> None:
        """One message of the browser that answers no call of the bridge: a paused request is continued, or failed when
        it reaches this computer (`reaches_here`); a response or a WebSocket that reached this computer all the same is
        a `violation`; another event's name is kept in `events`."""
        method = found.get("method")
        if not isinstance(method, str):
            return
        raw = found.get("params")
        params: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        if method == "Fetch.requestPaused":
            raw = params.get("request")
            request: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
            url = str(request.get("url"))
            self.answered += 1
            message: dict[str, Any] = {"id": self.answered, "sessionId": found.get("sessionId")}
            if self.reaches_here(url):
                self.failed = [*self.failed[-99:], url[:MAX_URL]]
                message.update(
                    method="Fetch.failRequest",
                    params={"requestId": params.get("requestId"), "errorReason": "BlockedByClient"},
                )
            else:
                message.update(method="Fetch.continueRequest", params={"requestId": params.get("requestId")})
            self.socket.send(json.dumps(message))
            return
        if method == "Network.responseReceived":
            raw = params.get("response")
            response: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
            address, port = str(response.get("remoteIPAddress") or ""), response.get("remotePort")
            if address and local_address(address) and (address.strip("[]"), port) not in EXEMPT:
                self.violation = str(response.get("url"))[:MAX_URL]
            return
        if method == "Network.webSocketCreated":
            if self.reaches_here(str(params.get("url"))):
                self.violation = str(params.get("url"))[:MAX_URL]
            return
        if method == "Target.attachedToTarget":
            self.worker(params)
            return
        if method in ("ServiceWorker.workerRegistrationUpdated", "ServiceWorker.workerVersionUpdated"):
            self.service_worker(params)
            return
        self.events.append(method)
        del self.events[1000:]  # the first 1000 names are kept


def _registration() -> dict[str, Any]:
    return {"scope": None, "deleted": False, "scripts": set(), "targets": set(), "states": set()}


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
    (`Network`), and the page woken from its freeze (`close_tab`)."""
    session = str(browser.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"])
    browser.call("Fetch.enable", {"patterns": PATTERNS}, session)
    browser.call("Network.enable", None, session)
    # the tab's requests never go through a service worker of the site, whose own requests no check of the tab sees
    browser.call("Network.setBypassServiceWorker", {"bypass": True}, session)
    browser.call("ServiceWorker.enable", None, session)
    browser.call("Page.setWebLifecycleState", {"state": "active"}, session)
    return session


def tab(browser: Browser, home: Home) -> str:
    """The protocol session of the bridge's own tab (module docstring): the kept one while it is open, else a new one
    opened in the background. Popups of the kept tab are closed first; then the tab is attached with its requests
    paused (`_attach`), and only then its main frame's address is read: a kept tab that shows an address of this
    computer (`reaches_here`) is closed instead of used (Review 1 pass 2 of #1044 at eb18f64)."""
    browser.watch_workers()
    kept = _read_tab(home)
    pages = _pages(browser)
    if kept is not None and kept in pages:
        _close(browser, popups(pages, kept))
        session = _attach(browser, kept)
        frame = browser.call("Page.getFrameTree", None, session).get("frameTree")
        main = frame.get("frame") if isinstance(frame, dict) else None
        url = str(main.get("url", "")) if isinstance(main, dict) else ""
        if not (url.startswith(("http:", "https:")) and browser.reaches_here(url)):
            return session
        _close(browser, [kept])
    kept = str(browser.call("Target.createTarget", {"url": "about:blank", "background": True})["targetId"])
    _write_tab(home, kept)
    return _attach(browser, kept)


def _value(browser: Browser, session: str, expression: str) -> Any:
    """The value of an expression the bridge itself runs in the page; `failed` when it throws."""
    found = browser.call(
        "Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, session
    )
    if "exceptionDetails" in found:
        raise Unavailable("failed")
    return found.get("result", {}).get("value")


class Operation:
    """One `host.browser.*` operation on the bridge's tab."""

    def __init__(self, browser: Browser, session: str, watch: hostgate.OffWatch) -> None:
        self.browser = browser
        self.session = session
        self.watch = watch

    def step(self) -> None:
        """Between two steps: `off` when the bridge was switched off, `failed` past the operation's time."""
        if self.watch.off():
            raise Stopped(hostgate.OFF)
        if time.monotonic() > self.browser.deadline:
            raise Stopped("failed")

    def value(self, expression: str) -> Any:
        self.step()
        return _value(self.browser, self.session, expression)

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
            shot = self.value(SNAPSHOT_JS % (MAX_SNAPSHOT, json.dumps(REFS)))
            shot = shot if isinstance(shot, dict) else {}
            result["snapshot"] = str(shot.get("text", ""))[:MAX_SNAPSHOT]
            result["truncated"] = shot.get("truncated") is True
        return result

    def failed(self, error: str, snapshot: bool) -> dict[str, Any]:
        return {**self.page(snapshot), "ok": False, "error": error[:MAX_ERROR]}

    def navigate(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Open the address and wait for the new document's event (`load`, or `domcontentloaded`), never past the
        operation's time or a switch off. The browser's own endpoint is never opened (module docstring)."""
        self.step()
        snapshot = params.get("snapshot", True) is True
        if refused_address(params["url"], self.browser.port):
            return self.failed(REFUSED_ADDRESS, snapshot)
        self.browser.call("Page.enable", None, self.session)
        self.browser.events.clear()
        found = self.browser.call("Page.navigate", {"url": params["url"]}, self.session)
        if found.get("errorText"):
            return self.failed(f"the page did not open: {found['errorText']}", snapshot)
        wanted = LOADED if params.get("wait_until", "load") == "load" else INTERACTIVE
        while wanted not in self.browser.events:
            self.step()
            self.browser.pump()
        return self.page(snapshot)

    def locate(self, params: Mapping[str, Any], *, focus: bool = False) -> tuple[float, float] | str:
        """The middle of the target in the viewport (scrolled into view), or the error of a failed action."""
        clear = params.get("clear", True) is True
        args = (json.dumps(REFS), json.dumps(params["target"]), json.dumps(focus), json.dumps(clear))
        found = self.value(LOCATE_JS % args)
        if isinstance(found, dict) and found.get("error") == "selector":
            return "the target is no ref of the last snapshot and no valid CSS selector"
        if not isinstance(found, dict) or not all(isinstance(found.get(axis), int | float) for axis in ("x", "y")):
            return "no element of that target on the page: take a new snapshot"
        return float(found["x"]), float(found["y"])

    def click(self, params: Mapping[str, Any]) -> dict[str, Any]:
        snapshot = params.get("snapshot", True) is True
        found = self.locate(params)
        if isinstance(found, str):
            return self.failed(found, snapshot)
        x, y = found
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.step()
            event = {"type": kind, "x": x, "y": y, "button": "left" if kind != "mouseMoved" else "none"}
            self.browser.call("Input.dispatchMouseEvent", {**event, "clickCount": 1}, self.session)
        time.sleep(SETTLE_SECONDS)
        return self.page(snapshot)

    def type(self, params: Mapping[str, Any]) -> dict[str, Any]:
        snapshot = params.get("snapshot", True) is True
        found = self.locate(params, focus=True)
        if isinstance(found, str):
            return self.failed(found, snapshot)
        self.step()
        self.browser.call("Input.insertText", {"text": params["text"]}, self.session)
        if params.get("submit") is True:
            enter = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}
            self.browser.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **enter}, self.session)
            self.browser.call("Input.dispatchKeyEvent", {"type": "keyUp", **enter}, self.session)
        time.sleep(SETTLE_SECONDS)
        return self.page(snapshot)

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
    opener: Callable[..., ClientConnection] = connect,
    get: Callable[..., Any] = httpx.get,
) -> dict[str, Any]:
    """Carry out one `host.browser.*` operation (module docstring): the page after it (`result_host_browser`), or
    `Unavailable`."""
    check(op_type, params)
    if watch.off(now=True):
        raise Unavailable(hostgate.OFF)
    browser = Browser(endpoint(environ, user_home, get), time.monotonic() + OPERATION_SECONDS, opener, watch)
    stopped, session = False, None
    try:
        session = tab(browser, home)
        return ACTIONS[op_type](Operation(browser, session, watch), params)
    except ProtocolError:
        raise Unavailable("failed") from None
    except Stopped:
        stopped = True
        raise
    finally:
        close_tab(browser, home, tab_too=stopped, session=session)
        browser.close()


def close_tab(browser: Browser, home: Home, *, tab_too: bool = True, session: str | None = None) -> None:
    """After every operation (Review 1 pass 2 of #1044 at eb18f64, defect A): freeze the bridge's tab (`session`,
    `Page.setWebLifecycleState` `frozen`, which holds after the connection ends), so no timer, request or delayed popup
    of its page runs until the next operation wakes it (`_attach`); then close the popups it opened (`popups`), also one
    opened in the last moment. After off or a timeout (`Stopped`, `tab_too`) the tab itself is closed first and
    forgotten (the next operation opens a new one). Without the off watch and on a time of its own (`CLOSE_SECONDS`); a
    browser that does not answer or a tab already closed leaves nothing more to do. Before all that, the service worker
    registrations the operation made are unregistered and its paused service workers closed (pass 3 at d485508, defect
    C, `Browser.started`)."""
    target = _read_tab(home)
    if tab_too:
        with contextlib.suppress(OSError):
            (home.path / TAB_FILE).unlink()
    browser.watch, browser.violation = None, None
    browser.deadline = time.monotonic() + CLOSE_SECONDS
    with contextlib.suppress(Unavailable):
        ours: list[str] = []
        if session is not None:  # the service workers the operation registered: gone from the owner's profile
            browser.call("Target.getTargets")  # reads what the browser reported meanwhile first
            ours = browser.started()
            for key in ours:
                scope = str(browser.registrations[key]["scope"])
                with contextlib.suppress(ProtocolError):
                    browser.call("ServiceWorker.unregister", {"scopeURL": scope}, session)
                # a paused installing worker keeps its registration alive and would run once the connection ends:
                # clearing the origin's service workers ends both at once (only where the operation registered one)
                with contextlib.suppress(ProtocolError, ValueError):
                    origin = f"{urlsplit(scope).scheme}://{urlsplit(scope).netloc}"
                    browser.call(
                        "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "service_workers"}, session
                    )
        _settle_workers(browser, ours)
        if target is None:
            return
        with contextlib.suppress(ProtocolError):
            if tab_too:
                _close(browser, [target])
            elif session is not None:
                browser.call("Page.setWebLifecycleState", {"state": "frozen"}, session)
        with contextlib.suppress(ProtocolError):
            _close(browser, popups(_pages(browser), target))


SETTLE_ROUNDS = 10
"""How often `_settle_workers` looks again for a service worker the browser starts anew (each a `STEP` apart)."""


def _settle_workers(browser: Browser, ours: list[str]) -> None:
    """Close the paused service workers and every one the browser starts anew, until the operation's registrations
    (`ours`, cleared by `close_tab`) are gone and no worker waits - at most `SETTLE_ROUNDS` looks."""
    for _ in range(SETTLE_ROUNDS):
        waiting, browser.waiting = browser.waiting, []
        _close(browser, waiting)
        time.sleep(STEP)
        browser.call("Target.getTargets")  # reads what the browser reported meanwhile
        kept = [browser.registrations[key] for key in ours]
        if not browser.waiting and all(found["deleted"] or "redundant" in found["states"] for found in kept):
            return


def close_all(home: Home, environ: Mapping[str, str], user_home: Path, **options: Any) -> bool:
    """Close the bridge's tab and every popup it opened, and forget the tab (`host off`, and when the bridge starts
    or stops serving; Review 1 pass 2 of #1044 at eb18f64, defect A). Nothing to do without a kept tab or without a
    browser the bridge can reach (False)."""
    if _read_tab(home) is None:
        return False
    try:
        url = endpoint(environ, user_home, options.get("get", httpx.get))
        browser = Browser(url, time.monotonic() + CLOSE_SECONDS, options.get("opener", connect))
    except Unavailable:
        return False
    try:
        close_tab(browser, home)
    finally:
        browser.close()
    return True
