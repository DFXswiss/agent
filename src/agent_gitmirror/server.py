"""The two HTTP listeners of the Git mirror.

**Main listener** (HTTPS with `TLS_DIR`, else plain HTTP):

- `POST /<owner>/<name>.git/git-upload-pack`: one fetch of Git's protocol version 2 against a ticket `git.fetch`;
- `POST /<owner>/<name>.git/session/missing`, body `{"objects": [<sha>, ...]}`, against a ticket `session.write`: those
  of the objects the mirrored repository does not hold, `{"missing": [...]}`;
- `POST /<owner>/<name>.git/session/keep`, body one pack with one commit, against a ticket `session.write`: keep it as
  git data of the ticket's session (`sessions`), `{"commit": "<sha>"}`;
- `POST /<owner>/<name>.git/session/git-upload-pack`: the same fetch, of commits the ticket's session kept, against a
  ticket `session.read`;
- `POST /v1/sync`, body `{"repo": "owner/name"}`: the hub's signal against a ticket `git.sync`, `202`;
- `GET /health`: `200`, or `503` while no covered repository was fetched within three reconcile periods.

Every other request is `404 not_found`. A refusal is JSON `{"error": "<code>"}`. The ticket is checked before anything
that depends on the repository, so a client without one learns nothing about it.

**Metrics listener** (plain HTTP): `GET /metrics`.

Every connection carries one request. The request line, the headers and the body have one time limit together, a body
at most `BODY_BYTES`, a connection at most `HEAD_BYTES` more; only a request with a valid ticket `session.write` may
send more (`pack.PACK_BYTES`), within `SEND_SECONDS`. At most `CONNECTIONS` are open at a time. One log line per request
names the route, the covered repository and the result, never the ticket or a text of the client.
"""

from __future__ import annotations

import abc
import contextlib
import io
import json
import logging
import re
import shutil
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from agent_gitmirror import pack, sessions, ticket, wire
from agent_gitmirror.git import Git
from agent_gitmirror.metrics import OTHER, Metrics, Reading
from agent_gitmirror.schedule import SIGNAL, Scheduler
from agent_gitmirror.sessions import Scope
from agent_gitmirror.settings import NAME, OWNER, Settings
from agent_gitmirror.store import Store

LOG = logging.getLogger("agent_gitmirror")
BODY_BYTES = 1024 * 1024
HEAD_BYTES = 64 * 1024
SIGNAL_BYTES = 1024
CONNECTIONS = 256
REQUEST_SECONDS = 20.0
"""The time a client has for its whole request, and for the TLS handshake before it."""
WRITE_SECONDS = 30.0
"""The time a client has to take one piece of the answer."""
SERVE_SECONDS = 900.0
"""The time limit of one `git upload-pack`."""
EXIT_SECONDS = 10.0
SEND_SECONDS = 60.0
"""The time a client has for the body of a request of `session.write`."""
NAMES_BYTES = 5 * 1024 * 1024
"""The most bytes of a list of object IDs: `pack.OBJECTS` of them fit."""
WRITES = 4
"""How many packs of sessions are taken at a time; each is held in memory."""
UNREAD_SECONDS = 2.0
"""How long the rest of a refused request is read, so the client gets the refusal and no reset connection."""
CHUNK = 64 * 1024
STALE_PERIODS = 3
FETCH_PATH = re.compile(rf"/({OWNER}/{NAME})\.git/git-upload-pack")
SESSION_PATH = re.compile(rf"/({OWNER}/{NAME})\.git/session/(missing|keep|git-upload-pack)")
SHA = re.compile(r"[0-9a-f]{40}")
BEARER = re.compile(r"[Bb]earer +(\S+)")
REQUEST_TYPE = "application/x-git-upload-pack-request"
RESULT_TYPE = "application/x-git-upload-pack-result"
GIT_ERROR = "internal"


class Refused(Exception):
    """The request ends with `status` and `{"error": code}`."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class Site:
    """What the handlers need: the parts of the running service."""

    def __init__(
        self,
        settings: Settings,
        git: Git,
        store: Store,
        scheduler: Scheduler,
        metrics: Metrics,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.git = git
        self.store = store
        self.scheduler = scheduler
        self.sessions = scheduler.sessions
        self.metrics = metrics
        self.clock = clock
        self.slots = threading.BoundedSemaphore(settings.max_serves)
        self.writes = threading.BoundedSemaphore(WRITES)

    def health(self) -> tuple[int, dict[str, object]]:
        oldest = self.clock() - STALE_PERIODS * self.settings.reconcile_seconds
        repos = self.settings.repos
        stale = sum((self.store.last_sync(repo) or 0) < oldest for repo in repos)
        good = stale < len(repos)
        return 200 if good else 503, {"status": "ok" if good else "stale", "repos": len(repos), "stale": stale}

    def figures(self) -> str:
        readings = [
            Reading(repo, self.store.last_sync(repo), self.store.last_maintenance(repo)) for repo in self.settings.repos
        ]
        disk = shutil.disk_usage(self.settings.root)
        return self.metrics.render(readings, disk.free, disk.total, self.clock())


class _Request(io.RawIOBase):
    """The bytes a client sends: at most `HEAD_BYTES + BODY_BYTES` in all, within `REQUEST_SECONDS` in all, unless
    `allow` gives it more."""

    def __init__(self, connection: socket.socket) -> None:
        self._connection = connection
        self._deadline = time.monotonic() + REQUEST_SECONDS
        self._left = HEAD_BYTES + BODY_BYTES

    def allow(self, size: int, seconds: float) -> None:
        """Let the client send `size` bytes more, and give it `seconds` from now."""
        self._left += size
        self._deadline = time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        self._connection.settimeout(left)
        size = self._connection.recv_into(memoryview(buffer)[: self._left])
        self._left -= size
        return size


class Server(ThreadingHTTPServer):
    """A listener whose connections, at most `CONNECTIONS`, all end with `stop`; `context` gives the TLS context of a
    new connection, or None for plain HTTP."""

    daemon_threads = False
    request_queue_size = 128

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        site: Site,
        context: Callable[[], ssl.SSLContext | None] = lambda: None,
    ) -> None:
        self.site = site
        self.context = context
        self._handler = handler
        self._guard = threading.Lock()
        self._open: set[socket.socket] = set()
        self._stopping = False
        self._room = threading.BoundedSemaphore(CONNECTIONS)
        super().__init__(address, handler)
        self._thread = threading.Thread(target=self.serve_forever, args=(0.1,), name="gitmirror-listener")

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # without the name lookup of `HTTPServer`
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """End the listener and every connection, and wait for their threads."""
        self.shutdown()
        self._thread.join()
        with self._guard:
            self._stopping = True
            for connection in self._open:
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
        self.server_close()

    def process_request(self, request: Any, client_address: Any) -> None:
        if self._room.acquire(blocking=False):
            super().process_request(request, client_address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._room.release()

    def finish_request(self, request: Any, client_address: Any) -> None:
        """Answer one connection in its own thread, after the TLS handshake where the listener speaks TLS."""
        connection: socket.socket = request
        with self._guard:
            if self._stopping:
                return
            self._open.add(connection)
        try:
            context = self.context()
            if context is not None:
                connection.settimeout(REQUEST_SECONDS)
                secured = context.wrap_socket(connection, server_side=True)
                with self._guard:
                    self._open.discard(connection)
                    self._open.add(secured)
                connection = secured
            self._handler(connection, client_address, self)
        finally:
            with self._guard:
                self._open.discard(connection)
            connection.close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A connection that failed outside a request, such as a TLS handshake: its kind only."""
        LOG.info("connection failed: %s", type(sys.exception()).__name__)


class Handler(BaseHTTPRequestHandler):
    """What both listeners share: one bounded request per connection, JSON refusals and one log line."""

    server: Server
    page = ""
    """The one address of the listener that answers `GET`."""
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_SECONDS
    route = "none"
    repo = "-"
    subject = ""
    result = "-"
    status = 0
    sent = 0

    def setup(self) -> None:
        super().setup()
        self.site = self.server.site
        self.rfile.close()
        self.source = _Request(self.connection)
        self.rfile = io.BufferedReader(self.source)
        self.unread = False
        """Whether a part of the request may be left on the connection."""

    def finish(self) -> None:
        super().finish()
        if self.unread:
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + UNREAD_SECONDS
                while (left := deadline - time.monotonic()) > 0:
                    self.connection.settimeout(left)
                    if not self.connection.recv(CHUNK):
                        break

    def version_string(self) -> str:
        return "agent-gitmirror"

    def log_message(self, *_args: Any) -> None:
        """The lines of the base class repeat texts of the client; `answered` writes the one line of a request."""

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """A request the base class refuses: an unknown method, or a head that is malformed or too long."""
        self.unread = True
        self.request_version = self.protocol_version  # a head that names none still gets a status line
        refusal = (404, "not_found") if code == 501 else (400, "request_invalid")
        LOG.info("request route=none status=%d result=%s", *refusal)
        self.answer(refusal[0], {"error": refusal[1]})

    def do_GET(self) -> None:
        self.answered(self.get)

    def do_POST(self) -> None:
        self.unread = True
        self.answered(self.post)

    def get(self) -> None:
        if self.path != self.page:
            raise Refused(404, "not_found")
        self.route = self.page[1:]
        self.answer(*self.shown())

    @abc.abstractmethod
    def shown(self) -> tuple[int, dict[str, object] | str]:
        """The status and the body of `page`."""

    def post(self) -> None:
        raise Refused(404, "not_found")

    def answered(self, action: Callable[[], None]) -> None:
        """Run `action`, answer its refusal and write the request's log line."""
        started = time.monotonic()
        try:
            action()
        except Refused as refused:
            self._refuse(refused.status, refused.code)
        except TimeoutError:
            self._refuse(408, "request_timeout")
        except OSError as error:
            LOG.info("request route=%s repo=%s ended: %s", self.route, self.repo, type(error).__name__)
            self._refuse(500, GIT_ERROR)
        except Exception as error:
            LOG.warning("request route=%s repo=%s failed: %s", self.route, self.repo, type(error).__name__)
            self._refuse(500, GIT_ERROR)
        LOG.info(
            "request route=%s repo=%s status=%d result=%s bytes=%d ms=%d%s",
            *(self.route, self.repo, self.status, self.result, self.sent),
            *(round((time.monotonic() - started) * 1000), self.subject),
        )

    def _refuse(self, status: int, code: str) -> None:
        """Answer with an error, unless an answer has begun: then the connection just ends early."""
        if not self.status:
            self.result = code
            with contextlib.suppress(OSError):
                self.answer(status, {"error": code})

    def answer(self, status: int, body: dict[str, object] | str) -> None:
        """A whole answer: JSON, or the text of the metrics."""
        text = isinstance(body, str)
        raw = (body if isinstance(body, str) else json.dumps(body, separators=(",", ":"))).encode("utf-8")
        self.head(status, "text/plain; version=0.0.4; charset=utf-8" if text else "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def head(self, status: int, kind: str) -> None:
        """The first lines of an answer; the connection ends after it."""
        self.connection.settimeout(WRITE_SECONDS)
        self.status = status
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True


class MetricsHandler(Handler):
    page = "/metrics"

    def shown(self) -> tuple[int, dict[str, object] | str]:
        return 200, self.site.figures()


class MainHandler(Handler):
    page = "/health"

    def shown(self) -> tuple[int, dict[str, object] | str]:
        return self.site.health()

    def post(self) -> None:
        if self.path == "/v1/sync":
            self.route = "sync"
            self._sync()
            return
        named = SESSION_PATH.fullmatch(self.path)
        if named is not None:
            self._session(named.group(1).lower(), named.group(2))
            return
        match = FETCH_PATH.fullmatch(self.path)
        if match is None:
            raise Refused(404, "not_found")
        self.route = "fetch"
        name = match.group(1).lower()
        covered = name in self.site.settings.repos
        self.repo = name if covered else OTHER
        outcome = "error"
        try:
            outcome = self._fetch(name, covered)
        except Refused as refused:
            outcome = {"commit_missing": "miss"}.get(refused.code, "refused" if _of_ticket(refused.code) else "error")
            raise
        finally:
            self.site.metrics.request(self.repo, outcome)
        self.result = outcome

    def _ticket(self, use: str, repo: str | None) -> dict[str, Any]:
        """The payload of the request's ticket, valid for `use` and `repo`."""
        try:
            given = self.headers.get_all("Authorization", [])
            match = BEARER.fullmatch(given[0].strip()) if len(given) == 1 else None
            if match is None:
                raise Refused(401, "ticket_missing")
            try:
                payload = ticket.verify(
                    self.site.settings.hub_key, match.group(1), use=use, repo=repo, now=self.site.clock()
                )
            except ticket.TicketError as error:
                raise Refused(403 if error.code == "ticket_repo" else 401, error.code) from None
        except Refused as refused:
            self.site.metrics.refused(refused.code)
            raise
        if use != ticket.SYNC:
            self.subject = f" device={payload['device']} op={payload['op']}"
        if "session" in payload:
            self.subject += f" session={payload['session']}"
        return payload

    def _body(self, most: int) -> bytes:
        """The whole body, whose length the request names."""
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or re.fullmatch(r"[0-9]{1,18}", lengths[0]) is None
            or "Transfer-Encoding" in self.headers
            or "Content-Encoding" in self.headers
        ):
            raise Refused(400, "request_invalid")
        length = int(lengths[0])
        if length > most:
            raise Refused(413, "too_large")
        if most > BODY_BYTES:
            self.source.allow(length, SEND_SECONDS)
        body = self.rfile.read(length)
        if len(body) != length:
            raise Refused(400, "request_invalid")
        self.unread = False
        return body

    def _sync(self) -> None:
        payload = self._ticket(ticket.SYNC, None)
        try:
            named = json.loads(self._body(SIGNAL_BYTES))
        except (ValueError, RecursionError):
            raise Refused(400, "request_invalid") from None
        if not isinstance(named, dict) or set(named) != {"repo"} or not isinstance(named["repo"], str):
            raise Refused(400, "request_invalid")
        repo = named["repo"].lower()
        if repo != payload["repo"]:
            self.site.metrics.refused("ticket_repo")
            raise Refused(403, "ticket_repo")
        if repo not in self.site.settings.repos:
            raise Refused(404, "not_covered")
        self.repo = repo
        self.site.scheduler.request(repo, SIGNAL)
        self.result = "queued"
        self.answer(202, {"status": "queued"})

    def _fetch(self, repo: str, covered: bool) -> str:
        """Answer the fetch of `repo`; how: `hit` or `fetched`."""
        started = time.monotonic()
        self._ticket(ticket.FETCH, repo)
        if not covered:
            raise Refused(404, "not_covered")
        outcome = self._answered(repo, self.site.store.path(repo), lambda wants: self.site.store.ensure(repo, wants))
        self.site.metrics.served(repo, self.sent, time.monotonic() - started)
        return outcome

    def _session(self, repo: str, action: str) -> None:
        """Answer a request for the git data of the session its ticket names."""
        covered = repo in self.site.settings.repos
        self.route, self.repo = f"session-{action}", repo if covered else OTHER
        outcome = "error"
        try:
            reads = action == "git-upload-pack"
            scope = Scope.of(self._ticket(ticket.SESSION_READ if reads else ticket.SESSION_WRITE, repo))
            if not covered:
                raise Refused(404, "not_covered")
            if reads:
                kept = self.site.sessions
                self._answered(repo, kept.path(scope), lambda wants: "hit" if kept.holds(scope, wants) else "miss")
            else:
                self._ready(repo)
                self.answer(200, self._missing(scope) if action == "missing" else self._keep(scope))
            outcome = "ok"
        except Refused as refused:
            outcome = refused.code
            raise
        finally:
            self.site.metrics.session(self.repo, action, outcome)
        self.result = outcome

    def _missing(self, scope: Scope) -> dict[str, object]:
        """Which of the objects the body names the mirrored repository lacks."""
        try:
            named = json.loads(self._body(NAMES_BYTES))
        except (ValueError, RecursionError):
            raise Refused(400, "request_invalid") from None
        shas = named["objects"] if isinstance(named, dict) and named.keys() == {"objects"} else None
        if (
            not isinstance(shas, list)
            or not 0 < len(shas) <= pack.OBJECTS
            or not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in shas)
        ):
            raise Refused(400, "request_invalid")
        return {"missing": self.site.sessions.missing(scope, list(dict.fromkeys(shas)))}

    def _keep(self, scope: Scope) -> dict[str, object]:
        """Take the pack of the body."""
        if not self.site.writes.acquire(blocking=False):
            raise Refused(503, "busy")
        try:
            body = self._body(pack.PACK_BYTES)
            commit = self.site.sessions.keep(scope, body)
        except sessions.Refused as refused:
            raise Refused(507 if refused.code == "no_space" else 422, refused.code) from None
        finally:
            self.site.writes.release()
        self.site.metrics.received(scope.repo, len(body))
        return {"commit": commit}

    def _ready(self, repo: str) -> None:
        if not self.site.store.ready(repo):
            raise Refused(503, "not_ready")

    def _answered(self, repo: str, path: Path, look: Callable[[list[str]], str]) -> str:
        """Answer a fetch of `repo` from the repository at `path` once `look` finds every wanted commit; what it
        found."""
        kind = self.headers.get("Content-Type", "").strip().lower()
        if self.headers.get("Git-Protocol", "").strip() != "version=2" or kind != REQUEST_TYPE:
            raise Refused(400, "request_invalid")
        self._ready(repo)
        body = self._body(BODY_BYTES)
        try:
            wants = wire.wants(body)
        except wire.RequestInvalid:
            raise Refused(400, "request_invalid") from None
        if not self.site.slots.acquire(blocking=False):
            raise Refused(503, "busy")
        self.site.metrics.running(1)
        try:
            outcome = look(wants)
            if outcome == "miss":
                raise Refused(404, "commit_missing")
            self._serve(path, body)
        finally:
            self.site.metrics.running(-1)
            self.site.slots.release()
        return outcome

    def _serve(self, path: Path, body: bytes) -> None:
        """Stream the answer of `git upload-pack`. An answer that ends early, for a child that failed or a client that
        is gone, raises `ConnectionError` after it began: its last chunk never comes, so the client sees the loss."""
        chunked = self.request_version == "HTTP/1.1"
        args = ["upload-pack", "--stateless-rpc", "--strict", str(path)]
        with tempfile.TemporaryFile(dir=self.site.git.home.parent) as request:
            request.write(body)
            request.seek(0)
            with self.site.git.serving(args, request, SERVE_SECONDS) as process:
                assert process.stdout is not None  # a pipe (`Git.serving`)
                while piece := process.stdout.read(CHUNK):
                    if not self.status:
                        self.head(200, RESULT_TYPE)
                        if chunked:
                            self.send_header("Transfer-Encoding", "chunked")
                        self.end_headers()
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(piece), piece) if chunked else piece)
                    self.sent += len(piece)
                process.wait(EXIT_SECONDS)
        if process.returncode != 0 or not self.status:
            raise ConnectionError("upload-pack ended early")
        if chunked:
            self.wfile.write(b"0\r\n\r\n")


def _of_ticket(code: str) -> bool:
    return code.startswith("ticket_")
