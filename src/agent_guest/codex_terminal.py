"""The terminal of a session of the second agent program (ADR-544 section "Both agent programs"); standard library only.

The guest drives the second program as an app server over its standard input and output (``codex_stdio``). The program's
own terminal client can show such a server's conversation when it reaches it over a unix socket. This module is the one
place where both meet:

* ``Tap`` stands between the app server's pipes and the guest's protocol. It is the transport of ``CodexStdioSession``
  and passes the guest's lines on unchanged. What the program says goes to the guest and to every terminal client.
* ``Endpoint`` listens on the session's own socket, takes only a client of the session's own account (``SO_PEERCRED``)
  and speaks the one framing the client uses (WebSocket text frames after an HTTP upgrade).

The client is a screen and a keyboard, never a second driver of the program:

* It never starts a turn itself. A typed text becomes ``Typed`` and goes to the guest's own prompt queue
  (``Handler.submit``), so its journal, state, rules and approvals are those of every other prompt. The same holds for
  compacting the conversation and for beginning a new one. A text typed while a turn runs is refused with the
  program's own error for a turn that takes no steering; the client then keeps it and sends it as the next turn.
* Every method is refused unless ``FORWARDED``, ``THREAD_READS`` or ``_answer`` names it. A forwarded request carries
  only the parameters this module builds, so no client selects a thread, a model, a permission or a directory.
* The program's own requests (approvals) reach only the guest, which decides them by the session's policy.

Bounds: a line for the guest keeps the guest's own bound; a line for or from a client is at most ``MAX_CLIENT_LINE``,
and a client that opens a conversation past it gets it without its earlier turns and with a line that says so; a
typed text is at most ``MAX_TYPED``, a longer one is refused with that reason before the session takes it; a client
that does not read ``MAX_PENDING`` bytes is disconnected and never holds the session up; at most ``MAX_CLIENTS``
connections, one that has not finished its handshake included.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_guest.codex_stdio import (
    COMPACTION_ITEM,
    MAX_COMPACTIONS,
    MAX_LINE,
    READ_CHUNK,
    Compaction,
    CompactionEnds,
    StdioTransport,
)

MAX_CLIENT_LINE = 16 * 1024 * 1024
MAX_TYPED = 256 * 1024
"""Characters of one typed text: as many as a prompt of the platform may have (``text_256k`` of ``guest/objects.json``),
which the program's line holds with everything the guest adds (``codex_stdio.MAX_PROMPT``)."""
MAX_PENDING = 32 * 1024 * 1024
MAX_GUEST_PENDING = 8 * 1024 * 1024
"""Bytes waiting for the guest's protocol; the pump then stops reading, as the pipe itself held them back before."""
MAX_CLIENTS = 4
MAX_HANDSHAKE = 16 * 1024
SEND_SECONDS = 10.0
POLL_SECONDS = 0.5
CLIENT_ID = "terminal-"
"""The prefix of a request ID this module gives a client's request: never one of the guest's, which are numbers."""
GUEST_METHODS = frozenset(
    {
        "response.failed",
        "item/agentMessage/delta",
        "item/started",
        "item/updated",
        "turn/started",
        "turn/completed",
    }
)
"""The notifications ``CodexStdioSession`` reads, with the end of a shortening (``_compaction_end``); every other one is
only for a screen."""
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
REFUSED_CODE = -32601
INVALID_CODE = -32600
REFUSED = "This session of the platform does not offer that here."
BUSY = "The session is not ready for that now."
RUNNING = "A turn is running: the text is sent when it ends."
ONLY_TEXT = "Only text can be sent here; put files into the window instead."
TOO_LONG = f"The text is too long: at most {MAX_TYPED} characters."
ANSWER_TOO_LONG = "The answer is too long for the terminal."
EARLIER = "The earlier conversation is too long to be shown here; the session still knows it. The web app shows it."
RESUME = "thread/resume"
WITHOUT_TURNS = "excludeTurns"
"""The parameter of ``thread/resume`` that leaves the turns out of the answer."""
_UNSENDABLE_RE = re.compile("[\\x00\\ud800-\\udfff]")
"""What no prompt of the platform holds: NUL and half a character."""

FORWARDED: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "account/read": lambda params: {},
    "collaborationMode/list": lambda params: {},
    "configRequirements/read": lambda params: {},
    "model/list": lambda params: {},
    "mcpServerStatus/list": lambda params: {},
}
"""Reads without a parameter of the client: what the program shows about itself."""
THREAD_READS: dict[str, tuple[str, ...]] = {
    "thread/read": ("includeTurns",),
    "thread/turns/list": ("cursor", "limit", "sortDirection", "itemsView"),
    "thread/items/list": ("cursor", "limit", "sortDirection", "turnId"),
}
"""Reads of the session's own thread and the client's parameters they keep; the thread is always the session's."""
EMPTY_LISTS: dict[str, dict[str, Any]] = {
    "hooks/list": {"data": []},
    "skills/list": {"data": []},
    "account/bedrock/checkGovCloudRequirements": {"required": False},
}
"""Questions of the client's start about what the platform's configuration switches off."""


@dataclass(frozen=True)
class Typed:
    """What a person asked for in the terminal, for the session's one worker: ``prompt`` (``text``), ``compact`` or
    ``renew``. ``done`` takes the program's answer, None when it was not carried out; only the first one counts, as a
    suspend may refuse what the worker has just taken."""

    kind: str
    text: str
    done: Callable[[dict[str, Any] | None], None]

    def __post_init__(self) -> None:
        answer, answered = self.done, threading.Lock()

        def once(found: dict[str, Any] | None) -> None:
            if answered.acquire(blocking=False):
                answer(found)

        object.__setattr__(self, "done", once)


class Handler(Protocol):
    """The session's side of the terminal (``sessions.SessionManager``)."""

    def submit(self, typed: Typed) -> bool:
        """Queue ``typed`` for the worker; False when the session takes nothing now."""

    def interrupt(self) -> bool:
        """End the running turn; False without one."""

    def opened(self) -> Mapping[str, Any] | None:
        """The program's answer that opened the session's thread, None before it."""

    def initialized(self) -> Mapping[str, Any] | None:
        """The program's answer to the guest's ``initialize``, None before it."""

    def recorded(self) -> bool:
        """Whether the thread had a turn, so the program can read it back."""


def _encode(message: Mapping[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def _compaction_end(ended: Compaction) -> bytes:
    """The line that tells the guest's protocol the end of a shortening: only its IDs, so nothing else the program
    writes there can break a bound or the form of a line of the guest."""
    item = {"type": COMPACTION_ITEM, "id": ended.item_id}
    params = {"threadId": ended.thread_id, "turnId": ended.turn_id, "item": item}
    return _encode({"method": "item/completed", "params": params}) + b"\n"


def _told_earlier(answer: dict[str, Any]) -> dict[str, Any]:
    """The answer that opens a conversation without its turns, with ``EARLIER`` as the only one the client shows. An
    answer that opens none stays as it is."""
    result = answer.get("result")
    thread = result.get("thread") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(thread, dict):
        return answer
    item = {"type": "agentMessage", "id": f"{CLIENT_ID}earlier-text", "text": EARLIER}
    turn = {"id": f"{CLIENT_ID}earlier", "items": [item], "status": "completed"}
    return {**answer, "result": {**result, "thread": {**thread, "turns": [turn]}}}


def frame(payload: bytes, opcode: int = 1) -> bytes:
    """One unmasked WebSocket frame, as a server sends it."""
    size = len(payload)
    if size < 126:
        head = bytes([0x80 | opcode, size])
    elif size < 65536:
        head = bytes([0x80 | opcode, 126]) + struct.pack(">H", size)
    else:
        head = bytes([0x80 | opcode, 127]) + struct.pack(">Q", size)
    return head + payload


def unmask(payload: bytes, mask: bytes) -> bytes:
    size = len(payload)
    if not size:
        return b""
    pattern = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(pattern, "big")).to_bytes(size, "big")


class Closed(Exception):
    """The client went, or sent something that is no message."""


class Client:
    """One connected terminal: its reader is the accepting thread's child, its writer a thread of its own, so a slow
    screen never holds the program's output up."""

    def __init__(self, connection: socket.socket, number: int) -> None:
        self.connection = connection
        self.number = number
        self.closed = False
        self._pending: deque[bytes] = deque()
        self._size = 0
        self._ready = threading.Condition()

    def send(self, payload: bytes, opcode: int = 1) -> None:
        with self._ready:
            if self.closed:
                return
            if self._size + len(payload) > MAX_PENDING:
                self._drop()
                return
            self._pending.append(frame(payload, opcode))
            self._size += len(payload)
            self._ready.notify_all()  # the writer, also while `flush` waits

    def write_loop(self) -> None:
        while True:
            with self._ready:
                while not self._pending and not self.closed:
                    self._ready.wait()
                if self.closed:
                    return
                data = self._pending.popleft()
            try:
                self.connection.sendall(data)
            except OSError:
                self.close()
                return
            with self._ready:
                self._size = sum(map(len, self._pending))
                self._ready.notify_all()

    def flush(self) -> None:
        """Wait until the client got what was said to it, at most ``POLL_SECONDS``: a refusal just before the terminal
        closes must reach the screen, and a screen that does not read holds nothing up."""
        with self._ready:
            self._ready.wait_for(lambda: self.closed or not self._size, POLL_SECONDS)

    def _drop(self) -> None:
        self.closed = True
        self._pending.clear()
        self._ready.notify_all()
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        with self._ready:
            if not self.closed:
                self._drop()

    def _exact(self, size: int) -> bytes:
        found = bytearray()
        while len(found) < size:
            try:
                chunk = self.connection.recv(min(size - len(found), READ_CHUNK))
            except TimeoutError:
                if self.closed:
                    raise Closed from None
                continue
            except OSError:
                raise Closed from None
            if not chunk:
                raise Closed
            found += chunk
        return bytes(found)

    def handshake(self) -> None:
        """The HTTP upgrade; ``Closed`` for anything else. No extension is taken, so every frame is plain text."""
        head = bytearray()
        while not head.endswith(b"\r\n\r\n"):
            if len(head) >= MAX_HANDSHAKE:
                raise Closed
            head += self._exact(1)
        lines = head.decode("latin-1").split("\r\n")
        fields = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines[1:])}
        key = fields.get("sec-websocket-key")
        if not lines[0].startswith("GET ") or fields.get("upgrade", "").lower() != "websocket" or not key:
            raise Closed
        accept = base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode(), usedforsecurity=False).digest())
        answer = (
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept.decode('ascii')}\r\n\r\n"
        )
        try:
            self.connection.sendall(answer.encode("ascii"))
        except OSError:
            raise Closed from None

    def receive(self) -> dict[str, Any]:
        """The next message; control frames are answered here."""
        parts = bytearray()
        while True:
            first, second = self._exact(2)
            opcode, size = first & 0x0F, second & 0x7F
            if first & 0x70 or not second & 0x80:
                raise Closed  # an extension nobody agreed to, or a client that does not mask
            if size == 126:
                size = struct.unpack(">H", self._exact(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._exact(8))[0]
            if size + len(parts) > MAX_CLIENT_LINE:
                raise Closed
            mask = self._exact(4)
            payload = unmask(self._exact(size), mask)
            if opcode == 8:
                raise Closed
            if opcode == 9:
                self.send(payload, 10)
            if opcode > 2:
                continue
            parts += payload
            if first & 0x80:
                break
        try:
            message = json.loads(parts)
        except (ValueError, RecursionError):
            raise Closed from None
        if not isinstance(message, dict):
            raise Closed
        return message


@dataclass
class _Forwarded:
    client: Client
    request_id: Any
    method: str
    params: dict[str, Any]


@dataclass(eq=False)
class Tap:
    """The guest's transport of the app server that shows its output to terminal clients (module docstring)."""

    transport: StdioTransport
    clock: Callable[[], float] = time.monotonic
    clients: list[Client] = field(default_factory=list, init=False)
    _forwarded: dict[str, _Forwarded] = field(default_factory=dict, init=False)
    _next: int = field(default=1, init=False)
    _buffer: bytearray = field(default_factory=bytearray, init=False)
    """The pump's: the line the program has begun, as far as it is kept."""
    _long: str = field(default="", init=False)
    """The pump's: where the rest of a begun line past its bound goes, ``guest`` or ``skipped``."""
    _chunks: deque[tuple[bytes, bool]] = field(default_factory=deque, init=False)
    """What waits for the guest, each with whether ``MAX_GUEST_PENDING`` counts it: not the end of a shortening."""
    _waiting: int = field(default=0, init=False)
    _ends: CompactionEnds = field(default_factory=CompactionEnds, init=False)
    _ends_waiting: int = field(default=0, init=False)
    """The ends of shortenings in ``_chunks``, at most ``MAX_COMPACTIONS``; one more is left out (``_end_to_guest``)."""
    _ended: Exception | None = field(default=None, init=False)
    _eof: bool = field(default=False, init=False)
    _closed: bool = field(default=False, init=False)
    _ready: threading.Condition = field(default_factory=threading.Condition, init=False)
    _write_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _pump: threading.Thread | None = field(default=None, init=False)

    # -- the guest's side (``codex_stdio.StdioTransport``) --------------------------------------------------------

    def write(self, data: bytes) -> None:
        with self._write_lock:
            self.transport.write(data)

    def read(self, size: int, timeout: float) -> bytes:
        deadline = self.clock() + timeout
        with self._ready:
            if self._pump is None and not self._closed:
                self._pump = threading.Thread(target=self._pump_loop, name="agent-guest-terminal-pump", daemon=True)
                self._pump.start()
            while not self._chunks:
                if self._ended is not None:
                    raise self._ended
                if self._eof or self._closed:
                    return b""
                left = deadline - self.clock()
                if left <= 0:
                    raise TimeoutError
                self._ready.wait(left)
            chunk, counted = self._chunks.popleft()
            if len(chunk) > size:
                self._chunks.appendleft((chunk[size:], counted))
                chunk = chunk[:size]
            elif not counted:
                self._ends_waiting -= 1
            if counted:
                self._waiting -= len(chunk)
            self._ready.notify_all()
            return chunk

    def close(self) -> None:
        with self._ready:
            self._closed = True
            self._ready.notify_all()
            clients = list(self.clients)
        for client in clients:
            client.flush()  # a text that was not taken is refused just before
            client.close()
        self.transport.close()  # the pump sees it with its next look and ends

    # -- the program's output -------------------------------------------------------------------------------------

    def _pump_loop(self) -> None:
        try:
            while not self._closed:
                try:
                    chunk = self.transport.read(READ_CHUNK, POLL_SECONDS)
                except TimeoutError:
                    continue
                if not chunk:
                    if self._buffer:
                        self._to_guest(bytes(self._buffer))
                    break
                start = 0
                while (end := chunk.find(b"\n", start)) >= 0:
                    self._buffer += chunk[start:end]
                    start = end + 1
                    self._begun()  # its end may come in the read in which it passes a bound
                    if self._long == "guest":
                        self._to_guest(b"\n")
                    elif not self._long:
                        self._line(bytes(self._buffer))
                    self._long = ""
                    self._buffer.clear()
                self._buffer += chunk[start:]
                self._begun()
        except Exception as error:
            with self._ready:
                self._ended = error if isinstance(error, OSError) else OSError("the program's output ended")
        finally:
            with self._ready:
                self._eof = True
                self._ready.notify_all()

    def _begun(self) -> None:
        """The line in ``_buffer``, looked at after every read and before a complete one is handed on: past the guest's
        bound it goes on to the guest as it comes (the guest's own bound ends the session, as without a terminal), or
        it is a client's and grows to ``MAX_CLIENT_LINE``; past that it is skipped to its end, and the client gets
        another answer (``_refuse_answer``)."""
        if not self._long and len(self._buffer) > MAX_LINE:
            owner = self._owner_of(self._buffer)
            if owner is None:
                self._long = "guest"
            elif len(self._buffer) > MAX_CLIENT_LINE:
                self._long = "skipped"
                self._refuse_answer(owner)
        if self._long == "guest" and self._buffer:  # an empty chunk would read as the end of the output
            self._to_guest(bytes(self._buffer))
        if self._long:
            self._buffer.clear()

    def _to_guest(self, data: bytes) -> None:
        with self._ready:
            while self._waiting > MAX_GUEST_PENDING and not self._closed:
                self._ready.wait(POLL_SECONDS)
            self._chunks.append((data, True))
            self._waiting += len(data)
            self._ready.notify_all()

    def _end_to_guest(self, ended: Compaction) -> None:
        """Hand on the end of a shortening. Only the guest's note of it needs it, so it takes no room of a message the
        guest waits for and never holds the program up; past ``MAX_COMPACTIONS`` unread ones it is left out."""
        with self._ready:
            if self._ends_waiting < MAX_COMPACTIONS:
                self._chunks.append((_compaction_end(ended), False))
                self._ends_waiting += 1
                self._ready.notify_all()

    @staticmethod
    def _owner_of(buffer: bytearray) -> str | None:
        """The client request a long line answers, from its first bytes (the program writes the ID first)."""
        head = b'{"id":"' + CLIENT_ID.encode("ascii")
        if not buffer.startswith(head):
            return None
        end = buffer.find(b'"', len(head))
        return bytes(buffer[7:end]).decode("ascii", "replace") if 0 < end < 128 else None

    def _refuse_answer(self, owner: str) -> None:
        """The answer to ``owner`` is too long. For a client that opens the conversation it is asked for once more
        without the turns, so the terminal of a very long one opens (``EARLIER``); every other question is refused."""
        with self._ready:
            found = self._forwarded.pop(owner, None)
        if found is None:
            return
        if found.method == RESUME and WITHOUT_TURNS not in found.params:
            self.forward(found.client, found.request_id, RESUME, {**found.params, WITHOUT_TURNS: True})
        else:
            refuse(found.client, found.request_id, ANSWER_TOO_LONG)

    def _line(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            message = None
        if not isinstance(message, dict):
            self._to_guest(line + b"\n")  # the guest judges it, as without a terminal
            return
        method, request_id = message.get("method"), message.get("id")
        if isinstance(method, str) and "id" in message:
            self._to_guest(line + b"\n")  # an approval or another request of the program: the guest alone answers
        elif isinstance(method, str):
            ended = self._ends.ended(message)
            if ended is not None:
                self._end_to_guest(ended)
            elif method in GUEST_METHODS:
                self._to_guest(line + b"\n")
            for client in list(self.clients):
                client.send(line)
        elif isinstance(request_id, str) and request_id.startswith(CLIENT_ID):
            with self._ready:
                found = self._forwarded.pop(request_id, None)
            if found is not None:
                if WITHOUT_TURNS in found.params:
                    message = _told_earlier(message)
                found.client.send(_encode({**message, "id": found.request_id}))
        else:
            self._to_guest(line + b"\n")

    # -- the clients' side ----------------------------------------------------------------------------------------

    def join(self, client: Client) -> None:
        with self._ready:
            self.clients.append(client)

    def leave(self, client: Client) -> None:
        with self._ready:
            if client in self.clients:
                self.clients.remove(client)
            for key in [key for key, found in self._forwarded.items() if found.client is client]:
                del self._forwarded[key]

    def forward(self, client: Client, request_id: Any, method: str, params: Mapping[str, Any]) -> None:
        """Ask the program ``method`` for ``client``; its answer goes to that client under its own ID."""
        with self._ready:
            own = f"{CLIENT_ID}{self._next}"
            self._next += 1
            self._forwarded[own] = _Forwarded(client, request_id, method, dict(params))
        try:
            self.write(_encode({"id": own, "method": method, "params": dict(params)}) + b"\n")
        except (OSError, ValueError):
            with self._ready:
                self._forwarded.pop(own, None)
            refuse(client, request_id, BUSY)


def reply(client: Client, request_id: Any, result: Mapping[str, Any]) -> None:
    client.send(_encode({"id": request_id, "result": dict(result)}))


def refuse(
    client: Client, request_id: Any, text: str, code: int = INVALID_CODE, data: Mapping[str, Any] | None = None
) -> None:
    error: dict[str, Any] = {"code": code, "message": text}
    if data is not None:
        error["data"] = dict(data)
    client.send(_encode({"id": request_id, "error": error}))


def typed_text(params: Mapping[str, Any]) -> str | None:
    """The text of a ``turn/start`` or ``turn/steer``: its text items alone. None when there is none, or when the input
    holds anything else (a picture, a skill, a character no prompt may have): nothing typed is dropped without a
    word."""
    items = params.get("input")
    if not isinstance(items, list) or not items:
        return None
    texts = []
    for item in items:
        text = item.get("text") if isinstance(item, dict) and item.get("type") == "text" else None
        if not isinstance(text, str):
            return None
        texts.append(text)
    found = "\n".join(texts)
    return found if found.strip() and not _UNSENDABLE_RE.search(found) else None


@dataclass(eq=False)
class Endpoint:
    """The session's terminal socket and the answers to its clients (module docstring)."""

    path: str
    uid: int
    tap: Tap
    handler: Handler
    chown: Callable[[str, int], None] = lambda path, uid: os.chown(path, uid, uid)
    peer_uid: Callable[[socket.socket], int] = lambda connection: _peer_uid(connection)  # noqa: PLW0108 - defined below
    _server: socket.socket | None = field(default=None, init=False)
    _number: int = field(default=0, init=False)
    _served: set[Client] = field(default_factory=set, init=False)
    """The connections that hold one of the ``MAX_CLIENTS`` places, from their acceptance on: one that never finishes
    its handshake counts as well."""
    _closed: bool = field(default=False, init=False)

    def open(self) -> None:
        """Listen. The socket belongs to the session's account alone; its directory is root's, so the session cannot
        put another socket in its place, and lets every account through to the socket: the mode is set after the
        directory is made, because the control service runs with ``UMask=0077``."""
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path)
        directory = os.path.dirname(self.path)
        os.makedirs(directory, exist_ok=True)
        for made in (os.path.dirname(directory), directory):
            os.chmod(made, 0o711)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(self.path)
            os.chmod(self.path, 0o600)
            self.chown(self.path, self.uid)
            server.listen(MAX_CLIENTS)
            server.settimeout(POLL_SECONDS)
        except OSError:
            server.close()
            with contextlib.suppress(OSError):
                os.unlink(self.path)  # nobody listens there
            raise
        self._server = server
        threading.Thread(target=self._accept_loop, args=(server,), name="agent-guest-terminal", daemon=True).start()

    def close(self) -> None:
        self._closed = True
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(OSError):
                os.unlink(self.path)
        for client in list(self._served):
            client.flush()
            client.close()

    def _accept_loop(self, server: socket.socket) -> None:
        while not self._closed:
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            connection.settimeout(SEND_SECONDS)
            try:
                known = self.peer_uid(connection) == self.uid
            except OSError:
                known = False
            if not known or len(self._served) >= MAX_CLIENTS:
                connection.close()
                continue
            self._number += 1
            client = Client(connection, self._number)
            self._served.add(client)
            name = "agent-guest-terminal-client"
            threading.Thread(target=self._serve, args=(client,), name=name, daemon=True).start()

    def _serve(self, client: Client) -> None:
        try:
            client.handshake()
            threading.Thread(target=client.write_loop, name="agent-guest-terminal-writer", daemon=True).start()
            self.tap.join(client)
            while True:
                self._message(client, client.receive())
        except Closed:
            pass
        finally:
            self.tap.leave(client)
            client.close()
            client.connection.close()
            self._served.discard(client)

    # -- the client's requests --------------------------------------------------------------------------------------

    def _message(self, client: Client, message: Mapping[str, Any]) -> None:
        method, request_id = message.get("method"), message.get("id")
        if not isinstance(method, str) or not isinstance(request_id, str | int):
            return  # `initialized`, or an answer to a request this client was never asked
        params = message.get("params")
        self._answer(client, request_id, method, params if isinstance(params, dict) else {})

    def _answer(self, client: Client, request_id: Any, method: str, params: Mapping[str, Any]) -> None:
        opened = self.handler.opened()
        thread = opened.get("thread") if opened is not None else None
        thread_id = thread.get("id") if isinstance(thread, dict) else None
        own = params.get("threadId") == thread_id
        if method == "initialize":
            self._known(client, request_id, self.handler.initialized())
        elif opened is None or thread_id is None:
            refuse(client, request_id, BUSY)
        elif method in EMPTY_LISTS:
            reply(client, request_id, EMPTY_LISTS[method])
        elif method in FORWARDED:
            self.tap.forward(client, request_id, method, FORWARDED[method](params))
        elif method == "config/read":
            self.tap.forward(client, request_id, method, {"includeLayers": False})
        elif method == "thread/loaded/list":
            reply(client, request_id, {"data": [thread_id], "nextCursor": None})
        elif method == "thread/list":
            reply(client, request_id, {"data": [], "nextCursor": None, "backwardsCursor": None})
        elif method == "thread/start" and not params.get("ephemeral"):
            self._typed(client, request_id, "renew", "")
        elif not own:
            refuse(client, request_id, REFUSED, REFUSED_CODE)
        else:
            self._on_thread(client, request_id, method, params, opened)

    @staticmethod
    def _known(client: Client, request_id: Any, answer: Mapping[str, Any] | None) -> None:
        if answer is None:
            refuse(client, request_id, BUSY)
        else:
            reply(client, request_id, answer)

    def _on_thread(
        self, client: Client, request_id: Any, method: str, params: Mapping[str, Any], opened: Mapping[str, Any]
    ) -> None:
        """A request about the session's own thread."""
        thread_id = params["threadId"]
        if method == RESUME:
            if self.handler.recorded():
                self.tap.forward(client, request_id, method, {"threadId": thread_id})
            else:
                reply(client, request_id, opened)  # a thread without a turn: the program has nothing to read back
        elif method in THREAD_READS and method != "thread/read" and not self.handler.recorded():
            reply(client, request_id, {"data": [], "nextCursor": None, "backwardsCursor": None})
        elif method in THREAD_READS:
            kept = {name: params[name] for name in THREAD_READS[method] if name in params}
            self.tap.forward(client, request_id, method, {**kept, "threadId": thread_id})
        elif method == "thread/unsubscribe":
            reply(client, request_id, {"status": "unsubscribed"})
        elif method == "thread/compact/start":
            self._typed(client, request_id, "compact", "")
        else:
            self._on_turn(client, request_id, method, params)

    def _on_turn(self, client: Client, request_id: Any, method: str, params: Mapping[str, Any]) -> None:
        """A request about a turn of the session's own thread, and the refusal of every other one."""
        if method == "turn/interrupt":
            if self.handler.interrupt():
                reply(client, request_id, {})
            else:
                refuse(client, request_id, BUSY)
        elif method == "turn/steer":
            data = {"message": RUNNING, "codexErrorInfo": {"activeTurnNotSteerable": {"turnKind": "review"}}}
            refuse(client, request_id, RUNNING, INVALID_CODE, data)
        elif method == "turn/start":
            text = typed_text(params)
            if text is None:
                refuse(client, request_id, ONLY_TEXT)
            elif len(text) > MAX_TYPED:
                refuse(client, request_id, TOO_LONG)
            else:
                self._typed(client, request_id, "prompt", text)
        else:
            refuse(client, request_id, REFUSED, REFUSED_CODE)

    def _typed(self, client: Client, request_id: Any, kind: str, text: str) -> None:
        def done(answer: dict[str, Any] | None) -> None:
            if answer is None:
                refuse(client, request_id, BUSY)
            else:
                reply(client, request_id, answer)

        if not self.handler.submit(Typed(kind, text, done)):
            refuse(client, request_id, BUSY)


def _peer_uid(connection: socket.socket) -> int:
    option = getattr(socket, "SO_PEERCRED", None)
    if option is None:  # a development machine without it: nobody is taken for the session's account
        return -1
    return int(struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, option, 12))[1])
