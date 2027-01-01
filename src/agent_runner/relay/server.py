"""The HTTP side of the central model relay (ADR-538 sections 3 and 3a; 05-runner.md section 10.2a).

`POST <relay>/<wire>/<path>` from the gateway of a session's guest, with `Authorization: Bearer <grant token>`:

1. **Grant** - the bearer token's SHA-256 names a grant of this executor that is the hub's newest for a session the
   hub still lists (`book.Book.find`): else `401` (`grant_unknown`, `grant_ended`) in the wire's error shape. While
   the book is not loaded, a token it does not name is answered `503` (`not_loaded`), which a client tries again: a
   client takes `401` as final, and after a restart the grant may well be known. Without a bearer token it is `401`.
2. **Wire and route** - `<wire>` is the wire of the session's family and `<path>` one of its routes: else `404`.
3. **Order** - the session's current access order names an access whose credential the executor opened
   (`book.Served`): else `503` with the reason (an order without an access or with a wait, a check that refused it;
   the loop reported `access_refused` for the latter). The relay takes no other access.
4. **Forward** - the body unchanged to `<upstream><path>` (the injection's own path where it names one,
   `families.Injection.upstream_path`) plus the query parameters `FORWARDED_QUERY`, with the
   headers of `families.upstream_headers` (the session's own credential-like headers removed, the injection added)
   and `Accept-Encoding: identity`; a provider that cannot be reached is `502`.
5. **Stream back unchanged** - status, the end-to-end headers and the body in chunks of at most 64 KiB as they
   arrive. An error answer (`>= 400`) is also kept, up to `ERROR_BYTES`, for the wire's refusal check. The answer to
   a session also names, for its gateway, the subscription record whose credential served the request, or that there is
   none (`SUBSCRIPTION_HEADER`, `book.Served.record_id`): the order may change under one grant, so only the relay knows
   it per request. The gateway keeps it back since the guest change `USAGE-SERVED-BY`; an older one passes it on to the
   program (an ID, no secret). An answer to a placed test run, which has no gateway, never names one.
6. **Report** - every `401`, `403`, `429`, `402` and refused model becomes an observation of the session's order, and
   the quota windows an answer carries become a reading of the access (`book.Reports`, written by the loop).

A request under the grant of a **placed test run** (`runs`, ADR-2970) takes the same steps with the limits of the run
before step 4 - a listed model, the token limit, `runs.PARALLEL` requests at once - and its answer is read to its end
and metered in step 5, also when the client went away. The checks of steps 1 and 3 are made again after its body was
read and once more when the provider is connected, right before the first byte is sent: a grant or an access that was
withdrawn meanwhile sends nothing. A request that was sent counts in every case, and one whose usage stays unknown uses
up the run's limit (`runs.Call`). Its observation names no order: only the quota windows count.

Connections: at most `MAX_CONNECTIONS` at once, one thread each (`BoundedServer`); one more is answered `503` before
its request is read and closed. Every read and write on a client's socket ends after `HANDLER_TIMEOUT` seconds, so a
stalled client frees its slot; the wait for the provider's answer is bounded by `READ_TIMEOUT`.

Secrets: the credential exists in the request to the provider only; the token, the credential and the bodies are never
logged. A log line names the session, the status and the reason.
"""

from __future__ import annotations

import contextlib
import http.client
import ssl
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from agent_guest import gateway as guest_gateway
from agent_guest.gateway_credentials import SUBSCRIPTION_HEADER
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, runs, wires

PREFIX = "/relay/v1/"
CHUNK = 64 * 1024
MAX_BODY = 32 * 1024 * 1024
ERROR_BYTES = 1024 * 1024
CONNECT_TIMEOUT = 30.0
READ_TIMEOUT = 600.0
HANDLER_TIMEOUT = 120.0
MAX_CONNECTIONS = 256
FORWARDED_QUERY = frozenset({"beta", "alt"})
"""Query parameters forwarded to the provider: the Messages wire's `beta`, the Gemini wire's `alt=sse` (ADR-1027)."""
OBSERVED = frozenset({401, 403, 429, 402})
DROPPED = frozenset(
    {
        "connection",
        "keep-alive",
        "transfer-encoding",
        "content-length",
        "trailer",
        "upgrade",
        "proxy-authenticate",
        "set-cookie",
        "server",
        "date",
        SUBSCRIPTION_HEADER,
    }
)
"""Response headers the relay does not pass on (it frames the body itself; the record is only ever its own word)."""
GRANT_REFUSALS = {
    books.GRANT_UNKNOWN: (401, "authentication_error"),
    books.GRANT_ENDED: (401, "authentication_error"),
    books.NOT_LOADED: (503, "api_error"),
}
"""The answer to a token the book names no session for (`book.Book.find`): only `NOT_LOADED` is worth another try."""
RUN_REFUSALS = {
    runs.NOT_LISTED: (400, "invalid_request_error"),
    runs.USED_UP: (403, "permission_error"),
    runs.BUSY: (429, "rate_limit_error"),
    books.GRANT_ENDED: (401, "authentication_error"),
}
"""The answer to a run's request outside its limits (`runs.Meter.begin`): only `BUSY` is worth another try."""


def time_text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


class _Refused(Exception):
    """A request of a run that is not sent to the provider, with the answer it gets (`Relay._refuse`)."""

    def __init__(self, status: int, kind: str, reason: str, served: books.Served | None) -> None:
        super().__init__(reason)
        self.status, self.kind, self.reason, self.served = status, kind, reason, served


class Relay:
    """The relay's request handling, independent of the socket server (tests call `handle` directly)."""

    def __init__(
        self,
        book: books.Book,
        reports: books.Reports,
        *,
        tls: Callable[[], ssl.SSLContext] = ssl.create_default_context,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        log: Callable[[str], None] = lambda _text: None,
        connect_timeout: float = CONNECT_TIMEOUT,
        read_timeout: float = READ_TIMEOUT,
    ) -> None:
        self.book = book
        self.reports = reports
        self.tls = tls
        self.now = now
        self.log = log
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        target = urlsplit(handler.path)
        wire_name, _, rest = (
            target.path[len(PREFIX) :].partition("/") if target.path.startswith(PREFIX) else ("", "", "")
        )
        wire = wires.WIRES.get(wire_name, wires.ANTHROPIC_MESSAGES)
        path = "/" + rest
        token = grants.bearer(handler.headers.get("Authorization"))
        found = self.book.find(token)
        if isinstance(found, str):
            self._refuse(handler, wire, *GRANT_REFUSALS[found], found, served=None)
            return
        if wire_name != found.family.wire.name or not wire.route(handler.command, path):
            self._refuse(handler, wire, 404, "not_found_error", "relay_route", served=found)
            return
        if found.secret is None or found.injection is None or found.upstream is None:
            self._refuse(handler, wire, 503, "api_error", found.refusal or books.NO_ACCESS, served=found)
            return
        size = handler.headers.get("Content-Length")
        if size is None or not size.isdigit() or int(size) > MAX_BODY:
            self._refuse(handler, wire, 400, "invalid_request_error", "body_length", served=found)
            return
        body = handler.rfile.read(int(size))
        query = {name: value for name, value in parse_qsl(target.query) if name in FORWARDED_QUERY}
        suffix = f"?{urlencode(query)}" if query else ""
        if found.run is None:
            upstream_path = found.injection.upstream_path(path) + suffix
            self._forward(handler, wire, found, path + suffix, body, upstream_path=upstream_path)
            return
        try:
            self._forward_run(handler, wire, token, path, body, suffix=suffix)
        except _Refused as refused:
            self._refuse(handler, wire, refused.status, refused.kind, refused.reason, served=refused.served)

    def _of_run(self, token: bytes | None) -> books.Served:
        """What the grant of a run is served with now, as `handle` reads it: `_Refused` when it ended or its access is
        withdrawn meanwhile."""
        found = self.book.find(token)
        if isinstance(found, str):
            raise _Refused(*GRANT_REFUSALS[found], found, None)
        if found.secret is None or found.injection is None or found.upstream is None:
            raise _Refused(503, "api_error", found.refusal or books.NO_ACCESS, found)
        return found

    def _forward_run(
        self,
        handler: BaseHTTPRequestHandler,
        wire: wires.Wire,
        token: bytes | None,
        path: str,
        body: bytes,
        *,
        suffix: str,
    ) -> None:
        """A request of a placed test run: forwarded only within the run's limits, and counted (module docstring). Its
        body may take as long as its client likes, and so may the connection to the provider: the grant is looked up
        again after both, and only what holds then is used. `_Refused` when it is not sent."""
        served = self._of_run(token)
        run, access, injection = served.run, served.run_access, served.injection
        assert run is not None
        assert access is not None
        assert injection is not None
        model = runs.model_in(body)
        if model is None:
            raise _Refused(400, "invalid_request_error", runs.BODY, served)
        reason = run.begin(model, self.now())
        if reason is not None:
            raise _Refused(*RUN_REFUSALS[reason], reason, served)
        call = runs.Call(access, free=path == runs.COUNT_ROUTE)

        def confirm() -> books.Served:
            now = self._of_run(token)
            if (now.upstream, now.injection) != (served.upstream, injection):
                raise _Refused(503, "api_error", books.NO_ACCESS, now)  # the connection is one for the access before
            if self.now() >= run.until:
                raise _Refused(*RUN_REFUSALS[books.GRANT_ENDED], books.GRANT_ENDED, now)
            assert now.run_access is not None
            call.access = now.run_access
            return now

        upstream_path = injection.upstream_path(path) + suffix
        try:
            self._forward(
                handler, wire, served, path + suffix, body, upstream_path=upstream_path, call=call, confirm=confirm
            )
        finally:
            run.finish(model, call.access, call.used(time_text(self.now())), unread=call.unread)

    def _refuse(
        self,
        handler: BaseHTTPRequestHandler,
        wire: wires.Wire,
        status: int,
        kind: str,
        reason: str,
        *,
        served: books.Served | None,
    ) -> None:
        session = "-" if served is None else served.session_id
        self.log(f"relay.refused session_id={session} status={status} reason={reason}")
        payload = wire.error(status, kind, f"The model relay refused the request ({reason}).")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(payload)
        handler.close_connection = True

    def _connect(self, upstream: str) -> tuple[http.client.HTTPConnection, str]:
        base = urlsplit(upstream)
        connection: http.client.HTTPConnection
        if base.scheme == "https":
            connection = http.client.HTTPSConnection(
                str(base.hostname), base.port, timeout=self.connect_timeout, context=self.tls()
            )
        else:
            connection = http.client.HTTPConnection(str(base.hostname), base.port, timeout=self.connect_timeout)
        connection.connect()
        assert connection.sock is not None
        connection.sock.settimeout(self.read_timeout)
        return connection, base.path.rstrip("/")

    def _forward(
        self,
        handler: BaseHTTPRequestHandler,
        wire: wires.Wire,
        served: books.Served,
        path: str,
        body: bytes,
        *,
        upstream_path: str,
        call: runs.Call | None = None,
        confirm: Callable[[], books.Served] | None = None,
    ) -> None:
        """`path` is the wire's (the model and the report are read from it), `upstream_path` the provider's
        (`families.Injection.upstream_path`). A run also has its `call`, which notes how far the request came, and
        `confirm`, asked once the provider is connected and before a byte is sent: what the run is served with then."""
        assert served.upstream is not None
        connection: http.client.HTTPConnection | None = None
        try:
            connection, base = self._connect(served.upstream)
            if confirm is not None:
                served = confirm()
            assert served.injection is not None
            assert served.secret is not None
            connection.putrequest("POST", base + upstream_path, skip_host=False, skip_accept_encoding=True)
            for name, value in families.upstream_headers(handler.headers.items(), served.injection, served.secret):
                connection.putheader(name, value)
            connection.putheader("Accept-Encoding", "identity")
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            if call is not None:
                call.sent = True
            upstream = connection.getresponse()
        except _Refused:
            assert connection is not None  # raised by `confirm`, which asks a connected provider's request
            connection.close()
            raise
        except (OSError, http.client.HTTPException, ValueError):
            if connection is not None:
                connection.close()
            self._refuse(handler, wire, 502, "api_error", "upstream_unreachable", served=served)
            return
        reading = None
        if call is not None:
            call.status = upstream.status
            call.reading = reading = runs.Reading()
        try:
            kept = self._stream(handler, upstream, served.record_id, reading)
        finally:
            connection.close()
        self._observe(wire, served, upstream, path=path, body=body, kept=kept)

    def _stream(
        self,
        handler: BaseHTTPRequestHandler,
        upstream: http.client.HTTPResponse,
        record: str | None,
        meter: guest_gateway.UsageMeter | None = None,
    ) -> bytes:
        """Send the answer on unchanged, with the `record` that served it named in its head; the start of an error
        answer is returned for the refusal check. With `meter` (a run) the answer is read to its end also when the
        client went away: what it used counts either way."""
        if meter is not None:
            return self._metered(handler, upstream, record, meter)
        self._head(handler, upstream, record)
        kept = bytearray()
        try:
            while chunk := upstream.read1(CHUNK):
                if upstream.status >= 400 and len(kept) < ERROR_BYTES:
                    kept.extend(chunk[: ERROR_BYTES - len(kept)])
                handler.wfile.write(chunk)
                handler.wfile.flush()
        except (OSError, http.client.HTTPException):
            pass  # the provider or the gateway broke off: what was sent stays sent, the status is still a fact
        return bytes(kept)

    def _metered(
        self,
        handler: BaseHTTPRequestHandler,
        upstream: http.client.HTTPResponse,
        record: str | None,
        meter: guest_gateway.UsageMeter,
    ) -> bytes:
        kept = bytearray()
        gone = False
        try:
            self._head(handler, upstream, record)
        except OSError:
            gone = True
        with contextlib.suppress(OSError, http.client.HTTPException):  # the provider broke off: counted as far as read
            while chunk := upstream.read1(CHUNK):
                guest_gateway.guarded(meter, partial(meter.feed, chunk), say=self._say)
                if upstream.status >= 400 and len(kept) < ERROR_BYTES:
                    kept.extend(chunk[: ERROR_BYTES - len(kept)])
                if not gone:
                    gone = not self._sent(handler, chunk)
        guest_gateway.guarded(meter, meter.finish, say=self._say)
        return bytes(kept)

    def _say(self, text: str) -> None:
        """A line about a run's meter; one that cannot be written fails nothing."""
        with contextlib.suppress(Exception):
            self.log(f"relay.meter {text}")

    def _sent(self, handler: BaseHTTPRequestHandler, chunk: bytes) -> bool:
        """Whether the client took the chunk."""
        try:
            handler.wfile.write(chunk)
            handler.wfile.flush()
        except OSError:
            return False
        return True

    def _head(self, handler: BaseHTTPRequestHandler, upstream: http.client.HTTPResponse, record: str | None) -> None:
        """The status and the headers of the answer, and the subscription record that served it."""
        handler.send_response(upstream.status)
        for name, value in upstream.getheaders():
            if name.lower() not in DROPPED:
                handler.send_header(name, value)
        if record is not None:
            handler.send_header(SUBSCRIPTION_HEADER, record)
        length = upstream.getheader("Content-Length")
        if length is not None and length.isdigit():
            handler.send_header("Content-Length", length)
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()

    def _observe(
        self,
        wire: wires.Wire,
        served: books.Served,
        upstream: http.client.HTTPResponse,
        *,
        path: str,
        body: bytes,
        kept: bytes,
    ) -> None:
        now = self.now()
        record: dict[str, Any] = {"status": upstream.status}
        refusal = wire.refusal_of(upstream.status, kept)
        if refusal is not None:
            record["refusal"] = refusal
            record["model"] = wire.model_of(path, body)
        wait = (upstream.getheader("Retry-After") or "").strip()
        if upstream.status >= 400 and wait.isdigit() and len(wait) <= 9:
            record["retry_after"] = int(wait)
        windows = tuple(wire.windows(dict(upstream.getheaders()), now))
        if refusal is None and upstream.status not in OBSERVED and not windows:
            return
        self.reports.add(
            books.Observation(
                session_id=served.session_id,
                seq=served.seq,
                record=record,
                at=time_text(now),
                windows=windows,
                owner_id=served.owner_id,
                subscription_id=served.subscription_id,
                kind=served.kind,
                copy=None if served.secret is None else served.secret.record,
            )
        )
        self.log(f"relay.answer session_id={served.session_id} status={upstream.status}")


def handler_class(relay: Relay) -> type[BaseHTTPRequestHandler]:
    """A request handler class bound to `relay`."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agent-relay"
        sys_version = ""
        timeout = HANDLER_TIMEOUT  # every read and write of the client's socket: a stalled client frees its slot

        def do_POST(self) -> None:
            relay.handle(self)

        def do_GET(self) -> None:
            relay.handle(self)

        def log_message(self, format: str, *args: Any) -> None:
            del format, args  # never the request line: the path names nothing secret, but nothing is logged twice

    return Handler


BUSY = (
    b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: 0\r\n"
    b"Retry-After: 1\r\nConnection: close\r\n\r\n"
)
"""The answer to a connection over `MAX_CONNECTIONS`, written before any byte of the request is read."""


class BoundedServer(ThreadingHTTPServer):
    """A threading HTTP server with at most `limit` connections at once (one thread each): a connection over the
    limit is answered `503` at once and closed, so an internet-facing socket never grows the threads without bound."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler], limit: int) -> None:
        super().__init__(address, handler)
        self.slots = threading.BoundedSemaphore(limit)
        self.refused = 0

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.refused += 1
            self.busy(request)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def busy(self, request: Any) -> None:
        """The answer of a connection over the limit, in the serving thread: `503` (`BUSY`)."""
        with contextlib.suppress(OSError):  # the client went away: nothing to answer
            request.sendall(BUSY)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Server:
    """The relay's listening socket in a thread of its own (`start`, `stop`)."""

    def __init__(self, relay: Relay, host: str, port: int, *, limit: int = MAX_CONNECTIONS) -> None:
        self.http = BoundedServer((host, port), handler_class(relay), limit)
        self._thread = threading.Thread(target=self.http.serve_forever, name="agent-relay", daemon=True)

    @property
    def port(self) -> int:
        return int(self.http.server_address[1])

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.http.shutdown()
        self.http.server_close()
