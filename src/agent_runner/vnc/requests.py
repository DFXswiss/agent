"""Device-request handler `vnc.open` (`<area>/requests.py:HANDLERS`; ADR-106, `contracts/requests/vnc.open.*`).

The owner asks for a VNC connection to the screen of a sandbox that waits for a human; the root body names it:

- `{kind: "login", id}` - the check for humans of the `claude.login` or `program.login` request `id` (offered by its
  `HumanCheck` while it waits, `agent_runner.vnc.screens`);
- `{kind: "session", id, browser_id?}` - the platform browser of the session `id`, whose task owner is the requester
  (the browser VM of ADR-085, while it is open); `browser_id` names the one browser session the person saw when asking,
  so a browser that took its place meanwhile is `no_screen` (the web always sends it, ADR-106 section 3a);
- `{kind: "mac", id}` - the dedicated Mac the session `id` works on, whose task owner is the requester (ADR-325
  section 4, `agent_runner.mac.screen.mac_offer`, while it is assigned).

The owner or an active agent of the owner opens a screen (ADR-106 section 3b, the owner's decision of 2026-12-27), and
only one of the owner's own: which principal signed is verified against the logs before the handler runs
(`agent_runner.requests.service`), and no sandbox of the owner with a screen under that target is `no_screen`. The log
line of an offer names who asked (`by=person` or `by=agent`).
The login of an organization's subscription (ADR-1892) offers its screen under the organization; an active admin's
`vnc.open` names the organization as `owner` (`agent_runner.requests.service.ORG_KINDS`), so the request acts for it and
finds that offer.

Otherwise the device starts the sandbox's VNC server with a one-time password, draws a fresh tunnel key and answers
`{step: "vnc", key, password, idle_seconds}` (sealed to the requester like every response, never logged). It joins the
tunnel at the hub (`GET /v1/device/vnc/{request}`, signed like the device WebSocket), waits up to `pair_wait` for the
client and then joins the VNC server (`workvm-vnc connect`) with the tunnel (`agent_runner.vnc.tunnel.splice`). The
connection ends when the process the screen was offered for goes on or ends (`ended`: the check passed, the login or
the browser session ended), after `idle` seconds without input (`idle`; by default the request's whole time, so
`timeout` comes first), when the viewer or the server closes it
(`closed`), when no client joined (`unpaired`) or when the request's time runs out (`timeout`, 5 s before its
end, `usable`). The VNC server is stopped on every path, one command of a screen after the other and never by the
request a newer one of the same screen replaced (`Screens.start`, `Screens.stop`); the final response
`{step: "done", reason}` names why. A server that does not start is `failed` with its cause: `screen_gone` (the
sandbox's display is gone), `screen_unreachable` (the sandbox does not answer), `screen_not_started` (the VNC server
failed) or `upstream_error` (any other cause, `failure_code`). Meanwhile the platform browser of a session stays open
and the session does not act in it (`Offer.hold`, ADR-106 section 4a).

**Joining.** While a screen the owner opened as a person is offered, the owner's agent may ask for its key with a
follow-up `{join: true}` (ADR-5429): the hub stores such a follow-up of an agent only with full access, the request
service verifies against the logs that the owner's own principal signed it, and the device asks the hub once more
directly before it answers (`Flow.confirm`). The answer is the offer itself, sealed to the one who asked and never
logged; it is not final, so the root's connection goes on and still has one client end. A follow-up of anything else,
or of a screen an agent opened, is answered `failed` `forbidden` and changes nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from websockets.exceptions import ConnectionClosed, WebSocketException

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.mac.screen import mac_offer
from agent_runner.requests.service import Flow, FollowUp, RequestClosed
from agent_runner.requests.shape import CODES
from agent_runner.sessions import records
from agent_runner.sync.ws import websocket_connect
from agent_runner.vnc.screen import ScreenError, VmScreen, one_time_password
from agent_runner.vnc.screens import Offer, screens_for
from agent_runner.vnc.tunnel import DEVICE, Connect, SocketClosed, Tunnel, TunnelBroken, new_key, splice
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.service import browsers_for

KINDS = ("login", "session", "mac")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BROWSER_ID_RE = re.compile(r"^br-[0-9a-f]{12}$")
TARGET = "/v1/device/vnc/{request}"
PAIRED = '{"type":"paired"}'
IDLE_SECONDS = 900.0
"""The whole time of a request: a viewer sends nothing while its person only looks at a picture that does not change,
so its silence ends nothing earlier than `usable` (ADR-106 section 4c)."""
PAIR_SECONDS = 120.0
CHECK_SECONDS = 5.0
MARGIN_SECONDS = 5.0
"""The end of a request's time that no connection uses: the VNC server stops and the final response goes out in it."""
JOIN = {"join": True}
"""The body of the one follow-up of a `vnc.open` (`contracts/requests/vnc.open.request.json`)."""
JOIN_PAUSES = (1.0, 3.0)
"""Seconds before the second and the third try to join the tunnel at the hub (`hub_end`)."""
CAUSES = {
    "mac_screen_failed": "screen_not_started",
    "docker_timeout": "screen_unreachable",
    "docker_unavailable": "screen_unreachable",
}
"""The failure code of a cause that a screen names in a word of its own (`failure_code`)."""
CLOSED = {"idle": "idle"}
"""Why `splice` ended, as the final response names it (everything else: the viewer or the server closed it)."""


@dataclass(frozen=True)
class VncOptions:
    """Time limits and seams (tests replace them through `context.vnc_options`)."""

    idle: float = IDLE_SECONDS
    pair_wait: float = PAIR_SECONDS
    check: float = CHECK_SECONDS
    connect: Connect = websocket_connect
    pauses: Sequence[float] = JOIN_PAUSES


def options(context: Any) -> VncOptions:
    found = getattr(context, "vnc_options", None)
    return found if isinstance(found, VncOptions) else VncOptions()


def _line(flow: Flow, text: str) -> None:
    flow.context.log.write(f"runner.vnc {text} request_id={flow.id}\n")
    flow.context.log.flush()


async def _fail(flow: Flow, code: str) -> None:
    _line(flow, f"failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True)


def target(body: Mapping[str, object]) -> tuple[str, str, str | None] | None:
    """`(kind, id, browser_id)` of a well-formed root body, else None; `browser_id` only for the kind `session`, None
    when the body names none."""
    kind, found = body.get("kind"), body.get("id")
    named = {"browser_id"} if kind == "session" and "browser_id" in body else set()
    if set(body) != {"kind", "id"} | named or kind not in KINDS:
        return None
    if not isinstance(found, str) or not UUID_RE.fullmatch(found):
        return None
    if not named:
        return str(kind), found, None
    browser = body["browser_id"]
    if not isinstance(browser, str) or not BROWSER_ID_RE.fullmatch(browser):
        return None
    return str(kind), found, browser


Watch = Callable[[], Awaitable[None]]


async def session_offer(
    flow: Flow, session_id: str, opts: VncOptions, browser_id: str | None = None
) -> tuple[Offer, Watch] | None:
    """The screen of the session's open platform browser when the requester owns the session's task and, with
    `browser_id`, when that very browser session is the open one; the offer and a watch that ends it when the browser
    session closes or loses its VM."""
    browsers = browsers_for(flow.context)
    if browsers is None:
        return None
    found = await browsers.running(session_id)
    if found is None:
        return None
    row, vm = found
    if browser_id is not None and row.browser_id != browser_id:
        return None  # another browser took the place of the one the person asked for
    async with browsers.db.connection() as conn:
        local = await records.get(conn, session_id)
    if local is None or local.owner_id != flow.user:
        return None
    shell = browsers.workvms.deps.shell_for(vm)

    async def spawn(argv: Any) -> Any:
        return await spawn_process(shell, argv)

    screen = VmScreen(shell, spawn)
    offer = Offer("session", session_id, flow.user, screen, hold=lambda: browsers.person(session_id))

    async def watch() -> None:
        while True:
            await asyncio.sleep(opts.check)
            again = await browsers.running(session_id)
            if again is None or again[1].id != vm.id:
                offer.ended.set()
                return

    return offer, watch


class WsSocket:
    """The device's tunnel WebSocket (`websockets`) with the tunnel's closed signal (`SocketClosed`)."""

    def __init__(self, raw: Any) -> None:
        self.raw = raw

    async def send(self, message: bytes) -> None:
        try:
            await self.raw.send(message)
        except ConnectionClosed:
            raise SocketClosed from None

    async def recv(self) -> Any:
        try:
            return await self.raw.recv()
        except ConnectionClosed:
            raise SocketClosed from None


@contextlib.asynccontextmanager
async def hub_end(flow: Flow, connect: Connect, pauses: Sequence[float]) -> AsyncIterator[WsSocket]:
    """The device's end of the request's tunnel at the hub. A refused or lost upgrade is tried again after each of
    `pauses`, signed anew; the last one raises (`OSError`, `WebSocketException`)."""
    path = TARGET.format(request=flow.id)
    client = flow.service.sync.client
    waits = list(pauses)
    async with contextlib.AsyncExitStack() as stack:
        while True:
            headers = client.signer.sign("GET", path, b"").headers
            try:
                raw = await stack.enter_async_context(connect(client.origin.ws_base_url + path, headers))
                break
            except (OSError, WebSocketException) as error:
                if not waits:
                    raise
                _line(flow, f"join_failed error={type(error).__name__}")
            await asyncio.sleep(waits.pop(0))
        yield WsSocket(raw)


async def _paired(socket: WsSocket) -> bool:
    try:
        return bool(await socket.recv() == PAIRED)
    except SocketClosed:
        return False


async def first_done(*futures: asyncio.Future[Any], timeout: float) -> set[asyncio.Future[Any]]:
    done, _ = await asyncio.wait(futures, timeout=max(timeout, 0.0), return_when=asyncio.FIRST_COMPLETED)
    return done


def usable(flow: Flow) -> float:
    """The seconds a connection may still last: the request's remaining time without `MARGIN_SECONDS`."""
    return flow.remaining() - MARGIN_SECONDS


async def serve(flow: Flow, offer: Offer, key: bytes, opts: VncOptions) -> str:
    """Join the tunnel and the VNC server until the connection ends (module docstring); why it ended."""
    ended = asyncio.ensure_future(offer.ended.wait())
    try:
        async with hub_end(flow, opts.connect, opts.pauses) as socket:
            paired = asyncio.ensure_future(_paired(socket))
            try:
                done = await first_done(paired, ended, timeout=min(opts.pair_wait, usable(flow)))
            finally:
                paired.cancel()
            if ended in done:
                return "ended"
            if paired not in done:
                return "unpaired"
            if not paired.result():
                return "closed"
            return await _join(flow, offer, Tunnel(key, flow.id, DEVICE), socket, ended=ended, idle=opts.idle)
    except TunnelBroken:
        return "broken"
    except (OSError, TimeoutError, WebSocketException):
        return "unreachable"
    finally:
        ended.cancel()


async def _join(
    flow: Flow, offer: Offer, tunnel: Tunnel, socket: Any, *, ended: asyncio.Future[Any], idle: float
) -> str:
    local = await offer.screen.connect()
    offer.viewers += 1
    _line(flow, "vnc_connected")
    spliced = asyncio.ensure_future(splice(local.reader, local.writer, socket, tunnel, idle=idle))
    try:
        done = await first_done(spliced, ended, timeout=usable(flow))
        if spliced in done:
            return CLOSED.get(spliced.result(), "closed")
        return "ended" if ended in done else "timeout"
    finally:
        spliced.cancel()
        await asyncio.gather(spliced, return_exceptions=True)
        offer.viewers -= 1
        await local.close()


async def vnc_open(flow: Flow) -> None:
    found = target(flow.body)
    if found is None:
        await _fail(flow, "upstream_error")
        return
    kind, target_id, browser_id = found
    opts = options(flow.context)
    watch: Watch | None = None
    if kind == "login":
        offer = screens_for(flow.context).find(kind, target_id, flow.user)
    elif kind == "mac":
        made = await mac_offer(flow, target_id, opts.check)
        offer, watch = (None, None) if made is None else made
    else:
        made = await session_offer(flow, target_id, opts, browser_id)
        offer, watch = (None, None) if made is None else made
    if offer is None:
        await _fail(flow, "no_screen")
        return
    async with offer.hold():
        await _offered(flow, offer, watch, opts)


def failure_code(reason: str) -> str:
    """The code of the contract for why a screen did not start: a dedicated Mac and a login container have words of
    their own (`CAUSES`), and one that no code stands for is `upstream_error`. The log keeps the word itself."""
    code = CAUSES.get(reason, reason)
    return code if code in CODES else "upstream_error"


async def _offered(flow: Flow, offer: Offer, watch: Watch | None, opts: VncOptions) -> None:
    """Start the screen's VNC server, answer the requester and serve the connection until it ends."""
    password, key = one_time_password(), new_key()
    screens, mine = screens_for(flow.context), object()
    watcher: asyncio.Future[None] | None = None
    try:
        await screens.start(offer, password, mine)
        watcher = asyncio.ensure_future(watch()) if watch is not None else None
        _line(flow, f"offered kind={offer.kind} by={'person' if flow.person else 'agent'}")
        idle = max(1, round(opts.idle))
        body = {"step": "vnc", "key": b64u_encode(key), "password": password, "idle_seconds": idle}
        await flow.respond(body)
        joiners = asyncio.ensure_future(_joiners(flow, body))
        try:
            reason = await serve(flow, offer, key, opts)
        finally:
            joiners.cancel()
            await asyncio.gather(joiners, return_exceptions=True)
    except ScreenError as error:
        _line(flow, f"start_failed reason={error.reason}")
        await _fail(flow, failure_code(error.reason))
        return
    finally:
        if watcher is not None:
            watcher.cancel()
        await screens.stop(offer, mine)
    _line(flow, f"closed reason={reason}")
    await flow.respond({"step": "done", "reason": reason}, final=True)


UNREACHABLE = "hub_unreachable"
"""The code of `RequestClosed` when the hub could not be reached (`RequestService.confirm`): no refusal."""


async def _joiners(flow: Flow, offered: Mapping[str, object]) -> None:
    """Answer the follow-ups of an offered screen until the connection ends (module docstring, **Joining**)."""
    while True:
        follow_up = await flow.wait_follow_up(max(flow.remaining(), 1.0))
        if follow_up is None:
            continue
        try:
            await _joiner(flow, follow_up, offered)
        except RequestClosed as closed:
            if closed.code != UNREACHABLE:
                _line(flow, "join_refused reason=closed")
                continue
            # the hub did not answer: nobody was refused, so the one who asked hears that and may ask again
            _line(flow, f"join_unanswered reason={UNREACHABLE}")
            with contextlib.suppress(RequestClosed):
                await flow.respond({"step": "failed", "code": "upstream_error"}, to=follow_up)


async def _joiner(flow: Flow, follow_up: FollowUp, offered: Mapping[str, object]) -> None:
    """One follow-up: `forbidden` unless the owner opened the screen as a person and the follow-up asks to join it;
    else the hub is asked once more whether it still serves both requests (`Flow.confirm`: an agent revoked since is
    refused there), and the answer is the offer, sealed to the one who asked."""
    if not flow.person or follow_up.request.body != JOIN:
        _line(flow, "join_refused reason=forbidden")
        await flow.respond({"step": "failed", "code": "forbidden"}, to=follow_up)
        return
    await flow.confirm(to=follow_up)
    _line(flow, f"joined by={'person' if follow_up.request.person else 'agent'}")
    await flow.respond(offered, to=follow_up)


HANDLERS: Mapping[str, Callable[..., Any]] = {"vnc.open": vnc_open}
