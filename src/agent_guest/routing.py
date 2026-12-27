"""HTTP/1.1 plumbing shared by the control socket and the API port (03-api.md sections 1 and 7, 05-runner.md §5.1).

Routes are data (``Route``) contributed by the discovered modules ``control_routes/*`` and ``api_routes/*``
(ADR-027 section 4); ``Router`` matches them and ``Handler`` serves them with ``http.server``:

* the request target is split into path and query; a repeated query parameter is refused
* an optional ``authorize(headers) -> bool`` runs before routing (control socket: bearer control token), so an
  unauthenticated caller learns nothing about the routes (``401 unauthorized``)
* path parameters are checked against their schema (``common.json#/$defs/uuid``); a mismatch is ``404 not_found``
* bodies need ``Content-Length`` (no chunked requests), at most ``Route.max_body`` bytes (``413 size_exceeded``);
  JSON bodies are parsed strictly (UTF-8, no duplicate keys, no ``NaN``) and, like query parameters, validated
  against ``Route.request_schema`` (``400 request_invalid`` with ``detail.pointers``)
* ``Route.body == "raw"`` hands the handler a bounded reader instead (tar streams, model requests)
* handlers return a ``Response``; raising ``HttpError`` produces the error body ``{"error": code, "detail"?}``
  (``detail.pointers``, the failed fields of the request; ``detail.cause``, a code that names why it failed); any
  other exception is logged to stderr and answered ``503 unavailable`` without exception text
* ``handler_timeout`` (API process: 10 s) bounds a handler; after it the client gets ``503 unavailable`` (or the
  route's ``on_timeout`` answer: the closed answer of a decision hook, HOT-51 stage 2)
* a streamed body with a ``close()`` is closed in the connection's thread once its sending ends, also when the client
  went away, and a late body of a timed-out handler in that handler's thread before it frees its slot (the model
  gateway then reads the rest of a platform answer for its usage, GST-04 decision 13)
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import Message
from http.server import BaseHTTPRequestHandler
from typing import Any, BinaryIO, Literal, cast
from urllib.parse import parse_qsl, urlsplit

from agent_guest.schema import SchemaSet, pointers

MAX_JSON_BODY = 1024 * 1024
_LENGTH_RE = re.compile(r"[0-9]{1,16}")
CHUNK = 64 * 1024
STATUS_BY_CODE = {
    "request_invalid": 400,
    "path_invalid": 400,
    "unauthorized": 401,
    "not_found": 404,
    "already_assigned": 409,
    "not_assigned": 409,
    "id_conflict": 409,
    "state_conflict": 409,
    "combination_unavailable": 409,
    "decision_missing": 409,
    "size_exceeded": 413,
    "rate_limited": 429,
    "sandbox_failed": 500,
    "unavailable": 503,
}


class HttpError(Exception):
    def __init__(
        self, code: str, status: int | None = None, detail: Sequence[str] = (), *, cause: str | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status if status is not None else STATUS_BY_CODE[code]
        self.detail = list(detail)
        self.cause = cause
        """Why the request failed, as a code (`detail.cause`, for example `enospc`); None names nothing."""


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: Message
    params: dict[str, str] = field(default_factory=dict)
    data: Any = None
    stream: BodyReader | None = None
    peer: tuple[str, int] | None = None
    """Client address of a TCP connection (``None`` on the unix sockets)."""
    server: tuple[str, int] | None = None
    """The server's own TCP address (``None`` on the unix sockets)."""
    arrived: float | None = None
    """``time.monotonic()`` when the handler took the request, before its body was read and before the router's
    timer started (HOT-51 stage 2: a decision hook's deadlines count from here, not from a late handler thread)."""


@dataclass
class Response:
    status: int = 200
    body: bytes | Iterable[bytes] = b""
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)
    sent: Callable[[], None] | None = None
    """Called once the whole answer was written; never for one that was discarded (a late handler) or broke off."""


def close_body(body: object) -> None:
    """``close()`` a response body that has one (the model gateway's relay ends its request there)."""
    close = getattr(body, "close", None)
    if close is not None:
        close()


def json_response(value: object, status: int = 200) -> Response:
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return Response(status=status, body=text.encode("utf-8"))


def error_response(error: HttpError) -> Response:
    body: dict[str, Any] = {"error": error.code}
    detail: dict[str, Any] = {}
    if error.detail:
        detail["pointers"] = error.detail[:32]
    if error.cause is not None:
        detail["cause"] = error.cause
    if detail:
        body["detail"] = detail
    return json_response(body, error.status)


def rate_limited(retry_after: int) -> Response:
    """``429 {"error":"rate_limited"}`` with ``Retry-After`` (too many failed token checks, ``authguard.py``)."""
    response = error_response(HttpError("rate_limited"))
    response.headers["Retry-After"] = str(retry_after)
    return response


RouteHandler = Callable[[Any, Request], Response]


@dataclass(frozen=True)
class Route:
    """One endpoint. ``path`` may contain ``{name}`` segments and end with ``/*`` (prefix route, rest in ``*``)."""

    method: str
    path: str
    handler: RouteHandler
    request_schema: str | None = None
    body: Literal["json", "none", "raw"] = "json"
    max_body: int = MAX_JSON_BODY
    path_params: Mapping[str, str] = field(default_factory=dict)
    timeout: float | None = None
    on_timeout: Callable[[], Response] | None = None
    """The answer instead of ``503 unavailable`` - after the handler's time, when every handler is busy, or after an
    unexpected error of the handler (HOT-51 stage 2: a decision hook always gets its closed answer)."""


class BodyReader:
    """Reads at most ``length`` bytes of a request body; unread rest is drained or the connection closed."""

    def __init__(self, stream: BinaryIO, length: int) -> None:
        self._stream = stream
        self.remaining = length

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > self.remaining:
            size = self.remaining
        data = self._stream.read(size) if size else b""
        self.remaining -= len(data)
        if size and not data:
            self.remaining = 0
            raise HttpError("request_invalid")
        return data


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _no_constant(name: str) -> object:
    raise ValueError(name)


LARGE_JSON = 1024 * 1024
"""Bodies above this size are parsed at most ``LARGE_PARSES`` at a time (HOT-55)."""
LARGE_PARSES = 2
_large_parses = threading.BoundedSemaphore(LARGE_PARSES)


def parse_json(data: bytes, *, gated: bool = True) -> Any:
    """Strict JSON: UTF-8, no duplicate keys, no ``NaN``/``Infinity``, bounded nesting; raises ``ValueError``.

    Parsing needs several times the size of the text (the decoded string and one object per value): a body above
    ``LARGE_JSON`` (model requests up to 32 MiB) waits until fewer than ``LARGE_PARSES`` are parsed, so many parallel
    sessions cannot add up their peaks (HOT-55). Dense JSON parses at about 20 ms per MiB, so a 32 MiB body holds the
    gate for about half a second. ``gated=False`` skips the gate: hook bodies (at most 16 MiB, one decision per session
    at a time) must never wait behind model requests, because their answer has to arrive within Claude Code's hook
    timeout."""
    if not gated or len(data) <= LARGE_JSON:
        return _parse(data)
    with _large_parses:
        return _parse(data)


def _parse(data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("nesting too deep") from None


class Router:
    def __init__(self, routes: Iterable[Route]) -> None:
        self._routes: list[tuple[Route, re.Pattern[str]]] = []
        seen: set[tuple[str, str]] = set()
        for route in routes:
            key = (route.method, route.path)
            if key in seen:
                raise ValueError(f"duplicate route {route.method} {route.path}")
            seen.add(key)
            self._routes.append((route, compile_path(route.path)))

    @property
    def routes(self) -> list[Route]:
        return [route for route, _ in self._routes]

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None:
        for route, pattern in self._routes:
            found = pattern.fullmatch(path)
            if found and route.method == method:
                return route, found.groupdict()
        return None


def _tcp(address: object) -> tuple[str, int] | None:
    """A TCP address ``(host, port)`` as a plain pair; anything else (a unix socket address) is ``None``."""
    if isinstance(address, tuple) and len(address) >= 2 and isinstance(address[0], str) and type(address[1]) is int:
        return address[0], address[1]
    return None


def compile_path(path: str) -> re.Pattern[str]:
    prefix = path.endswith("/*")
    parts = (path[:-2] if prefix else path).split("/")
    regex = "/".join(
        f"(?P<{part[1:-1]}>[^/]+)" if part.startswith("{") and part.endswith("}") else re.escape(part) for part in parts
    )
    if prefix:
        regex += "/(?P<rest>.*)"
    return re.compile(regex)


class Handler(BaseHTTPRequestHandler):
    """Serves ``server.router`` with ``server.context``; subclasses set ``timeout`` (socket read timeout)."""

    protocol_version = "HTTP/1.1"
    server_version = "agent-guest"
    sys_version = ""
    error_content_type = "application/json"
    error_message_format = '{"error":"%(explain)s"}'
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        """Request lines are not logged (they could name session paths); errors go through ``log_error``."""

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Errors of ``http.server`` itself (bad request line, unknown method) as ``{"error": code}`` bodies."""
        name = "not_found" if code in (404, 405, 501) else "request_invalid"
        if code in (405, 501):
            code = 404
        super().send_error(code, None, name)

    def version_string(self) -> str:
        return self.server_version

    def log_error(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"{self.server_version}: {format % args}\n")

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def do_HEAD(self) -> None:
        """Routes declare ``HEAD`` themselves (model gateway ``/model/api/hello``); the body is never sent."""
        self._dispatch()

    _reader: BodyReader | None = None

    def _dispatch(self) -> None:
        self._reset()
        arrived = time.monotonic()
        try:
            request, route = self._prepare()
            request.arrived = arrived
            response = self._run(route, request)
        except HttpError as error:
            response = error_response(error)
            if self._reader is None:
                # The body (if any) was not read: never parse its bytes as the next request.
                self.close_connection = True
        if self._reader is not None and self._reader.remaining:
            self.close_connection = True
        self._send(response)

    def _reset(self) -> None:
        self._reader = None

    def _prepare(self) -> tuple[Request, Route]:
        server: Any = self.server
        authorize: Callable[[Message], bool] | None = getattr(server, "authorize", None)
        if authorize is not None and not authorize(self.headers):
            raise HttpError("unauthorized")
        target = urlsplit(self.path)
        if not self.path.startswith("/"):
            raise HttpError("not_found")
        try:
            pairs = parse_qsl(target.query, keep_blank_values=True, strict_parsing=bool(target.query))
            query = _no_duplicates(pairs)
        except ValueError:
            raise HttpError("request_invalid") from None
        found = server.router.match(self.command, target.path)
        if found is None:
            raise HttpError("not_found")
        route, params = found
        schemas: SchemaSet = server.schemas
        for name, reference in route.path_params.items():
            if schemas.errors(reference, params[name]):
                raise HttpError("not_found")
        request = Request(method=self.command, path=target.path, query=query, headers=self.headers, params=params)
        request.peer, request.server = _tcp(self.client_address), _tcp(server.server_address)
        self._body(route, request)
        if route.request_schema is not None:
            instance = request.data if route.body == "json" else query
            violations = schemas.errors(route.request_schema, instance)
            if violations:
                raise HttpError("request_invalid", detail=pointers(violations))
        return request, route

    def _body(self, route: Route, request: Request) -> None:
        if "Transfer-Encoding" in self.headers:
            self.close_connection = True
            raise HttpError("request_invalid")
        values = self.headers.get_all("Content-Length") or (["0"] if route.body == "none" else [])
        text = values[0] if len(values) == 1 else ""
        if not _LENGTH_RE.fullmatch(text):
            self.close_connection = True
            raise HttpError("request_invalid")
        length = int(text)
        if route.body == "none":
            if length:
                self.close_connection = True
                raise HttpError("request_invalid")
            return
        if length > route.max_body:
            self.close_connection = True
            raise HttpError("size_exceeded")
        self._reader = BodyReader(cast(BinaryIO, self.rfile), length)
        if route.body == "raw":
            request.stream = self._reader
            return
        data = self._reader.read()
        try:
            request.data = parse_json(data)
        except ValueError:
            raise HttpError("request_invalid") from None

    def _run(self, route: Route, request: Request) -> Response:
        server: Any = self.server
        timeout: float | None = route.timeout if route.timeout is not None else getattr(server, "handler_timeout", None)
        if timeout is None:
            return self._call(route, request)
        outcome: list[Response] = []
        given_up: list[bool] = []
        decided = threading.Lock()

        def work() -> None:
            response = self._call(route, request)
            with decided:
                if not given_up:
                    outcome.append(response)
                    return
            # The client already got the timeout answer: end the late body here, while this handler holds its slot.
            close_body(response.body)

        # A server with a handler limit also bounds the handler threads (``handler_slots``).
        slots: threading.BoundedSemaphore = server.handler_slots
        if not slots.acquire(blocking=False):
            if route.on_timeout is not None:
                # every handler is busy: a decision hook gets its closed answer (HOT-51 stage 2)
                self.close_connection = True
                return route.on_timeout()
            raise HttpError("unavailable")

        def guarded() -> None:
            try:
                work()
            finally:
                slots.release()

        worker = threading.Thread(target=guarded, name="agent-guest-handler", daemon=True)
        try:
            worker.start()
        except RuntimeError:  # no thread could be started: the slot is freed, the request still answered
            slots.release()
            self.close_connection = True
            if route.on_timeout is not None:
                return route.on_timeout()
            raise HttpError("unavailable") from None
        worker.join(timeout)
        with decided:
            if not outcome:
                given_up.append(True)
        if given_up:
            # The handler keeps running in the background; its result is discarded (its body closed there).
            self.close_connection = True
            if route.on_timeout is not None:
                return route.on_timeout()
            raise HttpError("unavailable")
        return outcome[0]

    def _call(self, route: Route, request: Request) -> Response:
        server: Any = self.server
        try:
            return route.handler(server.context, request)
        except HttpError as error:
            return error_response(error)
        except Exception:
            sys.stderr.write(f"{self.server_version}: handler {route.method} {route.path} failed\n")
            traceback.print_exc(file=sys.stderr)
            if route.on_timeout is not None:
                return route.on_timeout()  # a decision hook answers closed, never 503 (HOT-51 stage 2)
            return error_response(HttpError("unavailable"))

    def _send(self, response: Response) -> None:
        try:
            self._write(response)
        finally:
            close_body(response.body)
        if response.sent is not None:
            response.sent()

    def _write(self, response: Response) -> None:
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Cache-Control", "no-store")
        for name, value in response.headers.items():
            self.send_header(name, value)
        if isinstance(response.body, bytes):
            self.send_header("Content-Length", str(len(response.body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.body)
            return
        self.send_header("Transfer-Encoding", "chunked")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        for chunk in response.body:
            if chunk:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
        self.wfile.write(b"0\r\n\r\n")
