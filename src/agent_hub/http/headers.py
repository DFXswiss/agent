"""Security headers on every HTTP response (03-api.md section 1, 06-web.md section 10.2, ADR-019).

The outermost hub middleware: it sets the headers on every response (API, errors, static files, the SPA page),
replacing any value a route set, adds `Cache-Control: no-store` to API responses that set no caching and the hub's own
time to every API response to a signed-in caller of a route that needs one (`Server-Timing`, 06-web.md section
12.2a), and answers `503 unavailable` (never exception text) when anything below fails before a response started.
It also runs the clock of every request and WebSocket (`agent_hub.http.timing`): from its arrival here until its
response is fully sent, or until a stream, long poll or WebSocket starts.
"""

from __future__ import annotations

import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.auth.keys import Principal
from agent_hub.errors import INTERNAL_ERROR, error_bytes
from agent_hub.http import timing
from agent_hub.http.context import PRINCIPAL_KEY, ROUTE_AUTH_KEY

LOG = logging.getLogger("agent_hub.http")
CSP = (
    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
    "form-action 'self' http://127.0.0.1:*; frame-ancestors 'none'"
)
"""`manifest-src` and `worker-src` admit only the web app manifest and the push-only service worker of the build
(06-web.md section 10.6): with `default-src 'none'` the browser would refuse the manifest. `'wasm-unsafe-eval'` lets
the same-origin scripts compile WebAssembly, for the OPAQUE module of the password methods (ADR-019 as amended by
ADR-563 section 11.2); inline script and `eval` stay forbidden."""
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", CSP.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"publickey-credentials-get=(self), publickey-credentials-create=(self)"),
)
_NAMES = frozenset(name for name, _ in SECURITY_HEADERS)
API_PREFIX = "/v1/"
SERVER_TIMING = b"server-timing"
"""The hub's own time of an API answer to a signed-in caller of a route that needs one (`signed_in`), from the
request's arrival at this middleware until its response starts (06-web.md section 12.2a): the browser shows it beside
the network time of the request (`PerformanceResourceTiming.serverTiming`, the developer tools), so a slow page tells
the hub's share from the network's. Same origin only: no `Timing-Allow-Origin`."""


SIGNED_ROUTES = frozenset({"browser", "device", "agent", "root"})
"""The authentication classes of the routes that need a signed caller (`agent_hub.http.routing.Auth`); `anon`,
`anon_or_browser` and `device_enroll` are open to an anonymous caller."""


def signed_in(scope: Scope) -> bool:
    """Whether the answer goes to a signed-in caller of a route that needs one: the pipeline authenticated a caller
    other than an anonymous one (`PRINCIPAL_KEY`) and the matched route's class is one of `SIGNED_ROUTES`
    (`ROUTE_AUTH_KEY`). Only such an answer names the hub's time. Every answer of a route open to anonymous callers -
    the configuration, the sign-in and recovery ceremonies, the invite lookup, also to a signed caller - and an error
    before the authentication never does, so its time stays in the noise of the network (ADR-563: an unknown handle
    answers in the timing class of a real one)."""
    principal = scope.get(PRINCIPAL_KEY)
    return (
        isinstance(principal, Principal)
        and principal.kind != "anonymous"
        and scope.get(ROUTE_AUTH_KEY) in SIGNED_ROUTES
    )


def server_timing(seconds: float) -> tuple[bytes, bytes]:
    """The `Server-Timing` header of an API answer that took `seconds` at the hub (`hub;dur=<ms>`, one decimal)."""
    return (SERVER_TIMING, f"hub;dur={max(0.0, seconds) * 1000:.1f}".encode("ascii"))


def json_response_messages(
    status: int, body: bytes, extra: list[tuple[bytes, bytes]], *, head: bool = False
) -> list[Message]:
    """The two ASGI messages of a complete JSON response; the answer to a `HEAD` keeps the `Content-Length` of `body`
    and sends none of it."""
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *extra,
    ]
    return [
        {"type": "http.response.start", "status": status, "headers": headers},
        {"type": "http.response.body", "body": b"" if head else body},
    ]


class SecurityHeaders:
    """ASGI middleware that adds the security headers to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await self._websocket(scope, receive, send)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        api = scope["path"].startswith(API_PREFIX)
        started = False
        begun = time.perf_counter()
        clock = timing.begin(scope, begun)

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(name, value) for name, value in message.get("headers", []) if name.lower() not in _NAMES]
                if api and not any(name.lower() == b"cache-control" for name, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
                if api:
                    headers = [(name, value) for name, value in headers if name.lower() != SERVER_TIMING]
                    if signed_in(scope):
                        headers.append(server_timing(time.perf_counter() - begun))
                message = {**message, "headers": [*headers, *SECURITY_HEADERS]}
                clock.started(int(message["status"]))
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                clock.sent()

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            LOG.error("request %s %s failed before a response", scope.get("method"), scope["path"], exc_info=True)
            if started:
                return
            for message in json_response_messages(
                503, error_bytes(INTERNAL_ERROR), [], head=scope.get("method") == "HEAD"
            ):
                await send_with_headers(message)
        finally:
            clock.finish()

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        """A WebSocket passes unchanged; its clock runs until the hub accepts or closes it (`agent_hub.http.timing`):
        accepted is status 101, closed before that 403 (the server refuses the upgrade), failed before either 500."""
        clock = timing.begin(scope, time.perf_counter())

        async def send_timed(message: Message) -> None:
            if not clock.recorded and message["type"] in ("websocket.accept", "websocket.close"):
                clock.started(101 if message["type"] == "websocket.accept" else 403)
            await send(message)

        try:
            await self.app(scope, receive, send_timed)
        except Exception:
            clock.status = 500
            raise
        finally:
            clock.finish()
