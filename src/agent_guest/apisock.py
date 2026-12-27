"""``api.sock``: JSON-lines request/response between the API process and the control process (05-runner.md §5.1).

The API process (user ``platform``) never opens the journal; it sends records and pending calls to the control
process over ``/run/agent-guest/api.sock`` (root:``platform`` 0660). One line per message, UTF-8 JSON objects:

* request ``{"id": <int>, "op": "<name>", "args": {...}}``
* response ``{"id": <same>, "ok": true, "result": {...}}`` or ``{"id": <same>, "ok": false, "error": "<code>",
  "detail"?: ["<pointer>", ...]}``

A connection carries any number of sequential requests. Lines longer than ``MAX_LINE`` bytes end the connection
after an error answer (``size_exceeded``). Ops are the core ops of the control process plus the discovered
``control_routes/<name>.py:API_OPS``; an op raises an exception with a ``code`` attribute (and optional
``detail``) to answer an error; anything else is logged and answered ``unavailable``.

Interface:

* ``ApiSockServer(path, ops, context)`` - threading unix-socket server (bound by the caller, see ``control.py``)
* ``ApiClient(path, timeout=15.0)`` - thread-safe client with a small connection pool; a pooled connection whose
  other end went away while idle (the control process started again: end of file, broken pipe, reset) empties the
  pool and the request goes once more on a new connection, so a restart of the other end fails no hook (HOT-42);
  while the control process is away (its socket missing or refusing, or a new connection broken before the request
  was sent: it is starting again, ``Restart=always``) the request waits for it, every ``RECONNECT_STEP`` seconds, at
  most ``RECONNECT_SECONDS`` and never longer than the call's own time limit - nothing was sent, so every op may wait;
  ``call(op, args, timeout=None) -> dict`` raises ``ApiSockError(code, detail)``; helpers ``hello()``,
  ``resolve_session(token, peer_uid=None) -> dict | None`` (raises ``AuthLimited`` while the failure limit of the
  connecting UID holds, ``authguard.py``), ``append(kind, body, session_id=None) -> int``,
  ``pending_create(session_id, kind, body) -> str``,
  ``pending_wait(pending_id, session_id, timeout, final=False) -> dict | None`` (a wait whose connection broke after
  it was sent is asked again for the rest of its time: it only reads the pending call - a ``final`` wait ends it only
  at its own time limit, never before the client's -, which the control process keeps in its journal across a
  restart)
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import selectors
import socket
import socketserver
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from typing import Any

from agent_guest.routing import parse_json

MAX_LINE = 4 * 1024 * 1024
POOL_SIZE = 8
WAIT_MARGIN = 5.0
RECONNECT_SECONDS = 10.0
"""How long a request waits for a control process that is away: it starts again one second after it ended
(``RestartSec=1s``) and needs a few seconds to open its journal and bind ``api.sock``."""
RECONNECT_STEP = 0.25
SENT = "sent"
"""``ApiSockError.detail`` of an ``unavailable`` after the request was sent: the op may have run, so it must not be
repeated blindly (HOT-51 stage 2, ``hooks._again``)."""
NOT_SENT = "not_sent"
"""``ApiSockError.detail`` of an ``unavailable`` before anything reached the control process (no connection, or the
send broke; a line cut off before its end is never run): the op did not run. An ``unavailable`` the control process
answered itself carries neither mark - the op may have run."""

ApiOp = Callable[[Any, dict[str, Any]], dict[str, Any]]


def token_sha256(token: str) -> str:
    """Hex SHA-256 of a session bearer token (the only form stored and sent over ``api.sock``)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ApiSockError(Exception):
    def __init__(self, code: str, detail: list[str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail or []


class AuthLimited(Exception):
    """The connecting UID has failed too many token checks; retry after ``retry_after`` seconds (ATK-36)."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(retry_after)
        self.retry_after = retry_after


def encode(message: Mapping[str, Any]) -> bytes:
    return (json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


class PromptShutdown(socketserver.UnixStreamServer):
    """A Unix socket server (this class first among the bases) whose `shutdown` ends `serve_forever` at once.

    The standard loop looks at a stop request only between two waits of `poll_interval` (`control.POLL_SECONDS`,
    0.5 s since HOT-55), so every `shutdown` waited up to that long, one server after the other: a guest's control
    service stopped in about one second. Here a wake socket waits beside the listening socket; `shutdown` writes to it.
    Like the standard `shutdown`, it waits until the loop has ended; a stop requested before the loop runs ends the
    loop at its start."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._wake_read, self._wake_write = socket.socketpair()
        self._stop_requested = threading.Event()
        self._loop_ended = threading.Event()
        self._loop_ended.set()
        try:
            super().__init__(*args, **kwargs)
        except BaseException:
            self._wake_read.close()
            self._wake_write.close()
            raise

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._loop_ended.clear()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self, selectors.EVENT_READ)
                selector.register(self._wake_read, selectors.EVENT_READ)
                while not self._stop_requested.is_set():
                    ready = {key.fd for key, _events in selector.select(poll_interval)}
                    if self._stop_requested.is_set():
                        break
                    if self._wake_read.fileno() in ready:
                        self._wake_read.recv(64)  # a wake of an earlier stop: nothing to do
                    if self.fileno() in ready:
                        self.handle_request()  # ready: takes the connection without waiting
                    self.service_actions()
        finally:
            self._stop_requested.clear()
            self._loop_ended.set()

    def shutdown(self) -> None:
        self._stop_requested.set()
        with contextlib.suppress(OSError):  # closed by `server_close` already: no loop to wake
            self._wake_write.send(b"\0")
        self._loop_ended.wait()

    def server_close(self) -> None:
        super().server_close()
        self._wake_read.close()
        self._wake_write.close()


class ApiSockServer(PromptShutdown, socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, path: str, ops: Mapping[str, ApiOp], context: Any) -> None:
        self.ops = dict(ops)
        self.context = context
        super().__init__(path, ApiSockHandler)


class ApiSockHandler(socketserver.StreamRequestHandler):
    server: ApiSockServer

    def handle(self) -> None:
        while True:
            line = self.rfile.readline(MAX_LINE + 1)
            if not line:
                return
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                self.wfile.write(encode({"id": None, "ok": False, "error": "size_exceeded"}))
                return
            self.wfile.write(encode(self._answer(line)))

    def _answer(self, line: bytes) -> dict[str, Any]:
        try:
            # not behind the gate for large bodies (routing.py): a line comes only from the local API process, at most
            # MAX_LINE, and may be a hook decision, which must never wait for other parses (HOT-55)
            message = parse_json(line, gated=False)
        except ValueError:
            return {"id": None, "ok": False, "error": "request_invalid"}
        ident = message.get("id") if isinstance(message, dict) else None
        if type(ident) is not int:
            return {"id": None, "ok": False, "error": "request_invalid"}
        op_name, args = message.get("op"), message.get("args", {})
        if set(message) - {"id", "op", "args"} or not isinstance(op_name, str) or not isinstance(args, dict):
            return {"id": ident, "ok": False, "error": "request_invalid"}
        op = self.server.ops.get(op_name)
        if op is None:
            return {"id": ident, "ok": False, "error": "not_found"}
        try:
            result = op(self.server.context, args)
        except Exception as error:
            code = getattr(error, "code", None)
            if not isinstance(code, str):
                sys.stderr.write(f"agent-guest-control: api op {op_name} failed\n")
                traceback.print_exc(file=sys.stderr)
                code = "unavailable"
            answer: dict[str, Any] = {"id": ident, "ok": False, "error": code}
            detail = getattr(error, "detail", None)
            if detail:
                answer["detail"] = list(detail)[:32]
            return answer
        return {"id": ident, "ok": True, "result": result}


def _gone(connection: _Connection) -> bool:
    """Whether the other end closed an idle pooled connection (a peek without waiting reads the end of file or fails);
    nothing is read from a live one."""
    sock = connection.socket
    timeout = sock.gettimeout()
    try:
        sock.setblocking(False)
        return sock.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True
    finally:
        sock.settimeout(timeout)


class _Connection:
    def __init__(self, path: str, timeout: float) -> None:
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(timeout)
        try:
            self.socket.connect(path)
        except OSError:
            self.socket.close()
            raise
        self.reader = self.socket.makefile("rb")

    def close(self) -> None:
        self.reader.close()
        self.socket.close()


def _time_left(limit: float, used: float) -> float:
    """What a call has left of its limit after waiting for the control process: at least one step for a last try, but a
    limit of a step or less is never exceeded."""
    if limit > RECONNECT_STEP:
        return max(limit - used, RECONNECT_STEP)
    if used >= limit:
        raise ApiSockError("unavailable", [NOT_SENT])
    return limit - used


class ApiClient:
    def __init__(
        self,
        path: str,
        timeout: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.path = path
        self.timeout = timeout
        self.clock = clock
        self.sleep = sleep
        self._idle: list[_Connection] = []
        self._lock = threading.Lock()
        self._next = 0

    def _wait_for_control(self, deadline: float) -> bool:
        """Wait one step for a control process that is away; False once the call's time for it is used up."""
        left = deadline - self.clock()
        if left <= 0:
            return False
        self.sleep(min(RECONNECT_STEP, left))
        return True

    def _acquire(self, timeout: float, *, fresh: bool = False) -> tuple[_Connection, bool]:
        """A connection and whether it was reused from the pool (`fresh`: always a new one)."""
        connection = None
        if not fresh:
            with self._lock:
                connection = self._idle.pop() if self._idle else None
        reused = connection is not None
        if connection is None:
            connection = _Connection(self.path, timeout)
        connection.socket.settimeout(timeout)
        return connection, reused

    def _release(self, connection: _Connection) -> None:
        with self._lock:
            if len(self._idle) < POOL_SIZE:
                self._idle.append(connection)
                return
        connection.close()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for connection in idle:
            connection.close()

    def call(self, op: str, args: Mapping[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            self._next += 1
            ident = self._next
        limit = self.timeout if timeout is None else timeout
        request = encode({"id": ident, "op": op, "args": dict(args or {})})
        fresh = False
        started = self.clock()
        deadline = started + min(limit, RECONNECT_SECONDS)
        while True:
            try:
                # the time a wait for the control process used is taken from the call's own limit
                left = _time_left(limit, self.clock() - started)
                connection, reused = self._acquire(left, fresh=fresh)
            except OSError:
                # no connection, nothing sent: the control process is away (starting again) - wait for it
                if self._wait_for_control(deadline):
                    continue
                raise ApiSockError("unavailable", [NOT_SENT]) from None
            if reused and _gone(connection):
                # a pooled connection whose other end went away while it was idle (the control process started
                # again): nothing was sent on it - the pool is emptied and a new connection is taken (HOT-42)
                connection.close()
                self.close()
                fresh = True
                continue
            try:
                connection.socket.sendall(request)
            except (BrokenPipeError, ConnectionResetError):
                # the send itself failed: the request did not reach the control process, once more on a new one
                connection.close()
                if reused:
                    self.close()
                    fresh = True
                    continue
                if self._wait_for_control(deadline):
                    continue
                raise ApiSockError("unavailable", [NOT_SENT]) from None
            except OSError:
                connection.close()
                raise ApiSockError("unavailable", [NOT_SENT]) from None
            try:
                # once sent, the op may have run: an end of file or a reset now is `unavailable`, never a resend
                # (an `append` must not run twice; review of HOT-42)
                answer = parse_json(connection.reader.readline(MAX_LINE + 1))
                if not isinstance(answer, dict) or answer.get("id") != ident:
                    raise ValueError("answer does not match the request")
            except (OSError, ValueError):
                connection.close()
                raise ApiSockError("unavailable", [SENT]) from None
            break
        self._release(connection)
        if answer.get("ok") is not True:
            raise ApiSockError(str(answer.get("error")), list(answer.get("detail", [])))
        return dict(answer["result"])

    def hello(self, timeout: float | None = None) -> dict[str, Any]:
        return self.call("hello", timeout=timeout)

    def resolve_session(self, token: str | None, peer_uid: int | None = None) -> dict[str, Any] | None:
        """The active session of a bearer token, or ``None``; only the token's SHA-256 leaves this process.

        ``peer_uid`` is the UID of the connecting process (``peer.peer_uid``; ``None``: binding off). A missing token
        is checked as the empty token, so it counts as a failed check too."""
        answer = self.call("session.resolve", {"token_sha256": token_sha256(token or ""), "peer_uid": peer_uid})
        retry = answer.get("retry_after")
        if type(retry) is int:
            raise AuthLimited(retry)
        session = answer["session"]
        return None if session is None else dict(session)

    def append(self, kind: str, body: Mapping[str, Any], session_id: str | None = None) -> int:
        return int(self.call("journal.append", {"kind": kind, "body": dict(body), "session_id": session_id})["seq"])

    def pending_create(self, session_id: str, kind: str, body: Mapping[str, Any]) -> str:
        result = self.call("pending.create", {"session_id": session_id, "kind": kind, "body": dict(body)})
        return str(result["pending_id"])

    def pending_wait(
        self, pending_id: str, session_id: str, timeout: float, final: bool = False
    ) -> dict[str, Any] | None:
        """The runner's answer to a pending call, None after `timeout`. A wait whose connection broke after it was sent
        (the control process ended under it) is asked again for the rest of `timeout`: it only reads (a `final` wait
        ends the call only at its own time limit, never before the client's end). One that broke when its time was
        over is None as well (no answer in time): the time a wait for the control process took before the send may
        have made the client stop reading before the control process answered. `final`: the tool's only wait for a
        read or work VM call - the control process ends the call when it stays unanswered (`pending.wait`,
        `guest.error pending_unanswered`)."""
        end = self.clock() + timeout
        while True:
            left = max(end - self.clock(), 0.0)
            args: dict[str, Any] = {"pending_id": pending_id, "session_id": session_id, "timeout": left}
            if final:
                args["final"] = True
            try:
                result = self.call("pending.wait", args, timeout=left + WAIT_MARGIN)
            except ApiSockError as error:
                if error.code != "unavailable" or SENT not in error.detail:
                    raise
                if self._wait_for_control(end):
                    continue
                return None
            return None if result["state"] == "waiting" else dict(result["answer"])
