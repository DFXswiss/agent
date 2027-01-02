"""U-GST-sessions (ADR-544 "Both agent programs"): the terminal of a session of the second agent program.

The pieces (``codex_terminal``, ``terminal_pane``) run over real unix sockets with a WebSocket client written here; the
session runs in the real manager with the scripted app server of ``test_codex_lifecycle``. What a person types becomes a
turn of the session's one worker, everything the platform does not offer is refused, and nothing but the session's own
account reaches the socket."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import struct
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from agent_guest import codex_terminal, sessions, terminal_pane, tmux
from agent_guest.codex_stdio import InterruptResult
from agent_guest.codex_terminal import Client, Closed, Endpoint, Tap, Typed
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_guest.sandbox import unit
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, TmuxRunner
from tests.platform.guest.sessions.test_codex_lifecycle import (
    FOLLOW_UP,
    FakeLauncher,
    FakeTransport,
    FakeUnitProcess,
    codex_request,
    enable,
    records,
    state_of,
    wait_for,
)

THREAD = "01a1ee56-5e00-7009-8f1b-340691d99f09"
SECOND_THREAD = "01a1ee56-5e00-7010-8f1b-340691d99f10"
OPENED = {"thread": {"id": THREAD}, "model": "gpt-5.2-codex"}
MASK = b"\x01\x02\x03\x04"
UNIT = unit.UNIT_PREFIX + SESSION


def masked(payload: bytes, opcode: int = 1, *, final: bool = True) -> bytes:
    """One frame as a client sends it."""
    size = len(payload)
    first = (0x80 if final else 0) | opcode
    if size < 126:
        head = bytes([first, 0x80 | size])
    elif size < 65536:
        head = bytes([first, 0x80 | 126]) + struct.pack(">H", size)
    else:
        head = bytes([first, 0x80 | 127]) + struct.pack(">Q", size)
    return head + MASK + codex_terminal.unmask(payload, MASK)


UPGRADE = (
    b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
    b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
)


class Screen:
    """The person's side of the socket: the program's own terminal client, stood in for."""

    def __init__(self, connection: socket.socket) -> None:
        self.connection = connection
        self.connection.settimeout(5)
        self.number = 0

    @classmethod
    def at(cls, path: str) -> Screen:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.connect(path)
        screen = cls(connection)
        screen.upgrade()
        return screen

    def upgrade(self) -> str:
        self.connection.sendall(UPGRADE)
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += self.exact(1)
        return head.decode()

    def exact(self, size: int) -> bytes:
        found = b""
        while len(found) < size:
            chunk = self.connection.recv(size - len(found))
            if not chunk:
                raise EOFError
            found += chunk
        return found

    def frame(self) -> tuple[int, bytes]:
        first, size = self.exact(2)
        if size == 126:
            size = struct.unpack(">H", self.exact(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", self.exact(8))[0]
        return first & 0x0F, self.exact(size)

    def message(self) -> dict[str, Any]:
        opcode, payload = self.frame()
        assert opcode == 1
        return dict(json.loads(payload))

    def send(self, message: Any) -> None:
        self.connection.sendall(masked(json.dumps(message).encode()))

    def ask(self, method: str, params: Any = None) -> dict[str, Any]:
        """Ask and return the answer; what the program says meanwhile is kept in ``told``."""
        self.number += 1
        self.send({"id": self.number, "method": method, "params": params})
        while (found := self.message()).get("id") != self.number:
            pass
        return found

    def close(self) -> None:
        self.connection.close()


# ---------------------------------------------------------------------------------------------------- frames and text


@pytest.mark.parametrize("size", [0, 1, 125, 126, 65535, 65536])
def test_a_frame_carries_every_size_both_ways(size: int) -> None:
    left, right = socket.socketpair()
    client, payload = Client(left, 1), json.dumps({"x": "y" * size}).encode()
    left.settimeout(5)
    threading.Thread(target=right.sendall, args=(masked(payload),), daemon=True).start()
    assert client.receive() == {"x": "y" * size}
    writer = threading.Thread(target=client.write_loop, daemon=True)
    writer.start()
    client.send(b"z" * size)
    assert Screen(right).frame() == (1, b"z" * size)
    client.close()
    client.close()  # a second close changes nothing
    client.send(b"late")
    writer.join(5)
    assert not writer.is_alive()
    assert codex_terminal.unmask(b"", MASK) == b""
    right.close()


def test_a_message_in_parts_with_a_ping_between_them_is_one() -> None:
    left, right = socket.socketpair()
    left.settimeout(5)
    client = Client(left, 1)
    threading.Thread(target=client.write_loop, daemon=True).start()
    right.sendall(masked(b'{"a":', final=False) + masked(b"ping", 9) + masked(b"", 10) + masked(b"1}", 0))
    assert client.receive() == {"a": 1}
    assert Screen(right).frame() == (10, b"ping")
    client.close()
    right.close()


@pytest.mark.parametrize(
    "sent",
    [
        b"\x81\x01x",  # not masked
        b"\xc1\x80",  # an extension nobody agreed to
        masked(b"", 8),  # the client says goodbye
        masked(b"no json"),
        masked(b"[1]"),
        b"\x81\xff" + struct.pack(">Q", codex_terminal.MAX_CLIENT_LINE + 1),
        b"\x81",  # it went in the middle
    ],
)
def test_what_is_no_message_ends_the_client(sent: bytes) -> None:
    left, right = socket.socketpair()
    left.settimeout(5)
    right.sendall(sent)
    right.close()
    with pytest.raises(Closed):
        Client(left, 1).receive()
    left.close()


def test_a_quiet_client_is_waited_for_until_it_is_closed() -> None:
    left, right = socket.socketpair()
    left.settimeout(0.01)
    client = Client(left, 1)
    timer = threading.Timer(0.05, lambda: setattr(client, "closed", True))
    timer.start()
    with pytest.raises(Closed):
        client.receive()
    timer.join()
    left.close()
    with pytest.raises(Closed):
        client._exact(1)  # the descriptor is gone
    right.close()


def test_a_screen_that_does_not_read_is_disconnected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_terminal, "MAX_PENDING", 10)
    left, right = socket.socketpair()
    client = Client(left, 1)
    client.send(b"12345")
    client.send(b"1234567")
    assert client.closed
    right.settimeout(5)
    assert right.recv(1) == b""
    right.close()
    broken = Client(left, 2)
    left.close()
    broken.send(b"x")
    broken.write_loop()  # the connection is gone: the client is closed, nothing is raised
    assert broken.closed


@pytest.mark.parametrize(
    "head",
    [
        b"POST / HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: a\r\n\r\n",
        b"GET / HTTP/1.1\r\nSec-WebSocket-Key: a\r\n\r\n",
        b"GET / HTTP/1.1\r\nUpgrade: websocket\r\n\r\n",
        b"x" * (codex_terminal.MAX_HANDSHAKE + 1),
    ],
)
def test_only_an_upgrade_opens_the_conversation(head: bytes) -> None:
    left, right = socket.socketpair()
    left.settimeout(5)
    threading.Thread(target=right.sendall, args=(head,), daemon=True).start()
    with pytest.raises(Closed):
        Client(left, 1).handshake()
    left.close()
    right.close()


def test_the_upgrade_names_the_accepted_key_and_ends_with_a_broken_connection() -> None:
    left, right = socket.socketpair()
    left.settimeout(5)
    opening = threading.Thread(target=Client(left, 1).handshake, daemon=True)
    opening.start()
    assert "Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n" in Screen(right).upgrade()
    opening.join(5)

    class Broken:
        left = UPGRADE

        def recv(self, size: int) -> bytes:
            found, self.left = self.left[:size], self.left[size:]
            return found

        def sendall(self, _data: bytes) -> None:
            raise OSError("gone")

    with pytest.raises(Closed):
        Client(Broken(), 1).handshake()  # type: ignore[arg-type]
    left.close()
    right.close()


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], "a\nb"),
        ([{"type": "text", "text": "  "}], None),
        ([{"type": "text", "text": 1}], None),
        ([{"type": "text", "text": "a"}, {"type": "localImage", "path": "/x"}], None),
        ([{"type": "text", "text": "a\x00"}], None),
        ([{"type": "text", "text": "a\ud800"}], None),
        (["a"], None),
        ([], None),
        ("a", None),
    ],
)
def test_only_typed_text_is_taken(given: Any, expected: str | None) -> None:
    assert codex_terminal.typed_text({"input": given}) == expected


# ---------------------------------------------------------------------------------------------------------------- tap


@dataclass
class Pipe:
    """The app server's pipes: ``said`` is what it writes, in chunks; an exception among them is raised."""

    said: list[Any] = field(default_factory=list)
    written: list[bytes] = field(default_factory=list)
    broken: bool = False
    closed: bool = False

    def write(self, data: bytes) -> None:
        if self.broken:
            raise OSError("gone")
        self.written.append(data)

    def read(self, _size: int, _timeout: float) -> bytes:
        found = self.said.pop(0) if self.said else b""
        if isinstance(found, BaseException):
            raise found
        return bytes(found)

    def close(self) -> None:
        self.closed = True


@dataclass(eq=False)
class Seen:
    """A client that records what it is sent."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False

    def send(self, payload: bytes) -> None:
        self.sent.append(json.loads(payload))

    def finish(self) -> None:
        self.closed = True


def line(**message: Any) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode() + b"\n"


def drained(tap: Tap) -> bytes:
    found = b""
    while chunk := tap.read(65536, 5):
        found += chunk
    return found


def test_the_guest_reads_what_it_read_before_and_a_screen_what_it_shows() -> None:
    delta = line(method="item/agentMessage/delta", params={"delta": "x"})
    shown = line(method="thread/tokenUsage/updated", params={})
    approval = line(id=7, method="item/commandExecution/requestApproval", params={})
    answer = line(id=1, result={})
    foreign = line(id="terminal-99", result={})
    last = answer + foreign + b"[1]\nno json\n"
    pipe = Pipe([delta + shown[:5], TimeoutError(), shown[5:] + approval, last, b"rest"])
    tap, screen = Tap(pipe), Seen()
    tap.join(screen)  # type: ignore[arg-type]
    assert drained(tap) == delta + approval + answer + b"[1]\nno json\n" + b"rest"
    assert screen.sent == [json.loads(delta), json.loads(shown)]  # never the program's own question


def test_a_client_gets_the_answer_to_its_question_under_its_own_id() -> None:
    pipe = Pipe()
    tap, asking, other = Tap(pipe), Seen(), Seen()
    for client in (asking, other):
        tap.join(client)  # type: ignore[arg-type]
    tap.forward(asking, "a", "model/list", {})  # type: ignore[arg-type]
    tap.forward(other, 4, "account/read", {})  # type: ignore[arg-type]
    assert [json.loads(data) for data in pipe.written] == [
        {"id": "terminal-1", "method": "model/list", "params": {}},
        {"id": "terminal-2", "method": "account/read", "params": {}},
    ]
    tap.leave(other)  # type: ignore[arg-type]
    tap.leave(other)  # type: ignore[arg-type]
    pipe.said = [line(id="terminal-1", result={"data": []}) + line(id="terminal-2", result={})]
    assert drained(tap) == b""
    assert (asking.sent, other.sent) == ([{"id": "a", "result": {"data": []}}], [])
    pipe.broken = True
    tap.forward(asking, "b", "model/list", {})  # type: ignore[arg-type]
    assert asking.sent[-1] == {
        "id": "b",
        "error": {"code": codex_terminal.INVALID_CODE, "message": codex_terminal.BUSY},
    }
    assert tap._forwarded == {}


def test_a_read_gives_at_most_its_size_and_waits_its_time() -> None:
    ready = threading.Event()

    class Slow(Pipe):
        def read(self, _size: int, _timeout: float) -> bytes:
            if self.said:
                return bytes(self.said.pop(0))
            ready.wait(5)
            return b""

    tap = Tap(Slow([b"abcdef\n"]))
    assert tap.read(3, 5) == b"abc"
    assert tap.read(10, 5) == b"def\n"
    with pytest.raises(TimeoutError):
        tap.read(1, 0.01)
    screen = Seen()
    tap.join(screen)  # type: ignore[arg-type]
    tap.close()
    assert (tap.read(1, 5), screen.closed) == (b"", True)
    ready.set()
    closed = Tap(Pipe([b"x"]))
    closed.close()
    assert closed.read(1, 5) == b""  # no pump starts any more


@pytest.mark.parametrize(
    ("error", "told"), [(OSError("pipe"), "pipe"), (RuntimeError("other"), "the program's output ended")]
)
def test_a_broken_pipe_is_the_guests_error(error: Exception, told: str) -> None:
    with pytest.raises(OSError, match=told):
        Tap(Pipe([error])).read(1, 5)


def test_a_line_past_the_guests_bound_is_judged_by_its_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """A long line of the program goes on to the guest as it comes, whose own bound ends the session; the long answer to
    a client is that client's, and one past the client's bound is refused to it and skipped to its end."""
    monkeypatch.setattr(codex_terminal, "MAX_LINE", 40)
    monkeypatch.setattr(codex_terminal, "MAX_CLIENT_LINE", 80)
    long = line(id=3, result={"text": "g" * 60})
    pipe = Pipe([long[:50], long[50:55], long[55:]])
    assert drained(Tap(pipe)) == long
    pipe = Pipe()
    tap, screen = Tap(pipe), Seen()
    for number in ("a", "b", "c"):
        tap.forward(screen, number, "thread/read", {})  # type: ignore[arg-type]
    fits = line(id="terminal-1", result={"text": "c" * 30})
    over = line(id="terminal-2", result={"text": "c" * 90})
    unknown = line(id="terminal-9", result={"text": "c" * 90})
    after = line(id=5, result={})
    pipe.said = [fits[:45], fits[45:], over[:90], over[90:95], over[95:] + unknown[:90], unknown[90:] + after]
    assert drained(tap) == after
    too_long = {"code": codex_terminal.INVALID_CODE, "message": "The answer is too long for the terminal."}
    assert screen.sent == [{"id": "a", "result": {"text": "c" * 30}}, {"id": "b", "error": too_long}]
    assert Tap._owner_of(bytearray(b'{"id":"terminal-' + b"1" * 200)) is None


def test_a_line_that_passes_its_bound_in_the_read_that_ends_it_is_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound holds wherever the reads of the program's output are cut: an answer of exactly the bound is the
    client's, one byte more is refused, also when its end comes in the same read; the guest's line stays whole."""
    monkeypatch.setattr(codex_terminal, "MAX_LINE", 40)
    monkeypatch.setattr(codex_terminal, "MAX_CLIENT_LINE", 80)

    def answer(number: int, size: int) -> bytes:
        empty = len(line(id=f"terminal-{number}", result={"text": ""})) - 1
        return line(id=f"terminal-{number}", result={"text": "c" * (size - empty)})

    pipe = Pipe()
    tap, screen = Tap(pipe), Seen()
    for number in ("a", "b", "c"):
        tap.forward(screen, number, "thread/read", {})  # type: ignore[arg-type]
    fits, over, parted = answer(1, 80), answer(2, 81), answer(3, 81)
    assert [len(text) - 1 for text in (fits, over, parted)] == [80, 81, 81]
    guests = line(id=3, result={"text": "g" * 60})
    pipe.said = [fits, over, parted[:79], parted[79:], guests]
    assert drained(tap) == guests
    too_long = {"code": codex_terminal.INVALID_CODE, "message": codex_terminal.ANSWER_TOO_LONG}
    assert screen.sent == [
        {"id": "a", "result": json.loads(fits)["result"]},
        {"id": "b", "error": too_long},
        {"id": "c", "error": too_long},
    ]


@pytest.mark.parametrize("second", ["opens", "refused", "long"])
def test_a_conversation_too_long_for_the_terminal_opens_without_its_earlier_turns(
    monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """Refusing the answer that opens the conversation would end the client again and again. It is asked for once more
    without the turns, and the person reads that the earlier ones are missing."""
    monkeypatch.setattr(codex_terminal, "MAX_LINE", 40)
    monkeypatch.setattr(codex_terminal, "MAX_CLIENT_LINE", 80)
    pipe = Pipe()
    tap, screen = Tap(pipe), Seen()
    tap.forward(screen, "a", "thread/resume", {"threadId": THREAD})  # type: ignore[arg-type]
    given: dict[str, dict[str, Any]] = {
        "opens": {"result": {"thread": {}}},
        "refused": {"error": {"code": -1}},
        "long": {"result": {"text": "c" * 90}},
    }
    lines = [line(id="terminal-1", result={"text": "c" * 90}), line(id="terminal-2", **given[second])]
    # in parts: what is too long is seen while the line still grows
    pipe.said = [part for text in lines for part in (text[:90], text[90:]) if part]
    assert drained(tap) == b""
    asked = {"id": "terminal-2", "method": "thread/resume", "params": {"threadId": THREAD, "excludeTurns": True}}
    assert json.loads(pipe.written[-1]) == asked
    assert len(pipe.written) == 2  # once more, never again
    too_long = {"code": codex_terminal.INVALID_CODE, "message": codex_terminal.ANSWER_TOO_LONG}
    [answer] = screen.sent
    if second == "opens":
        [turn] = answer["result"]["thread"].pop("turns")
        assert [item["text"] for item in turn["items"]] == [codex_terminal.EARLIER]
    assert answer == {"id": "a", **(given[second] if second != "long" else {"error": too_long})}


def test_the_program_waits_while_the_guest_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_terminal, "MAX_GUEST_PENDING", 5)
    monkeypatch.setattr(codex_terminal, "POLL_SECONDS", 0.01)
    pipe = Pipe([b"123456\n", b"abc\n"])
    tap = Tap(pipe)
    assert tap.read(1, 5) == b"1"
    assert drained(tap) == b"23456\nabc\n"


# ----------------------------------------------------------------------------------------------------------- endpoint


@dataclass
class Session:
    """The session's side (``codex_terminal.Handler``)."""

    thread: Mapping[str, Any] | None = field(default_factory=lambda: dict(OPENED))
    first: Mapping[str, Any] | None = field(default_factory=lambda: {"userAgent": "x"})
    had_turn: bool = True
    runs: bool = True
    takes: bool = True
    typed: list[Typed] = field(default_factory=list)

    def submit(self, typed: Typed) -> bool:
        self.typed.append(typed)
        return self.takes

    def interrupt(self) -> bool:
        return self.runs

    def opened(self) -> Mapping[str, Any] | None:
        return self.thread

    def initialized(self) -> Mapping[str, Any] | None:
        return self.first

    def recorded(self) -> bool:
        return self.had_turn


@dataclass
class Served:
    endpoint: Endpoint
    session: Session
    pipe: Pipe
    path: str

    def screen(self) -> Screen:
        return Screen.at(self.path)


@pytest.fixture
def served(terminal_sockets: str) -> Iterator[Served]:
    session, pipe = Session(), Pipe()
    path = f"{terminal_sockets}/x/app.sock"
    endpoint = Endpoint(path, 20000, Tap(pipe), session, chown=lambda _path, _uid: None, peer_uid=lambda _: 20000)
    endpoint.open()
    yield Served(endpoint, session, pipe, path)
    endpoint.close()


def test_every_request_of_a_client_is_answered_refused_or_forwarded_with_the_guests_parameters(served: Served) -> None:
    screen, session, pipe = served.screen(), served.session, served.pipe
    own = {"threadId": THREAD}
    empty: dict[str, Any] = {"data": [], "nextCursor": None, "backwardsCursor": None}
    answered: tuple[tuple[str, Any, Any], ...] = (
        ("hooks/list", None, {"data": []}),
        ("thread/loaded/list", {}, {"data": [THREAD], "nextCursor": None}),
        ("thread/list", {}, empty),
        ("thread/unsubscribe", own, {"status": "unsubscribed"}),
        ("turn/interrupt", own, {}),
    )
    refused: tuple[tuple[str, Any], ...] = (
        ("command/exec", {"command": ["id"]}),
        ("config/value/write", {}),
        ("fs/readFile", {"path": "/etc/passwd"}),
        ("thread/read", {"threadId": SECOND_THREAD}),
        ("thread/start", {"ephemeral": True}),
        ("turn/start", {"threadId": SECOND_THREAD, "input": [{"type": "text", "text": "x"}]}),
        ("thread/shellCommand", {**own, "command": "id"}),
        ("thread/settings/update", {**own, "model": "other"}),
    )
    forwarded: tuple[tuple[str, Any, Any], ...] = (
        ("model/list", {"cursor": "x"}, {}),
        ("config/read", {"cwd": "/", "includeLayers": True}, {"includeLayers": False}),
        ("thread/resume", {**own, "model": "other", "cwd": "/"}, own),
        ("thread/read", {**own, "includeTurns": True, "x": 1}, {"includeTurns": True, **own}),
        ("thread/turns/list", {**own, "limit": 5, "x": 1}, {"limit": 5, **own}),
    )
    assert screen.ask("initialize", {"clientInfo": {}})["result"] == {"userAgent": "x"}
    screen.send({"method": "initialized"})  # a notice, and an answer to nothing, are read past
    screen.send({"id": 1, "result": {}})
    screen.send({"id": [1], "method": "initialize"})
    for method, params, expected in answered:
        assert screen.ask(method, params)["result"] == expected, method
    for method, params in refused:
        assert screen.ask(method, params)["error"]["code"] == codex_terminal.REFUSED_CODE, method
    assert pipe.written == []  # nothing of all this reached the program
    # forwarded: only the parameters the guest builds
    for number, (method, params, sent) in enumerate(forwarded, start=1):
        screen.send({"id": f"f{number}", "method": method, "params": params})
        wait_for(lambda number=number: len(pipe.written) == number)
        assert json.loads(pipe.written[-1]) == {"id": f"terminal-{number}", "method": method, "params": sent}
    # a thread without a turn: the program has nothing to read back
    session.had_turn, session.runs = False, False
    assert screen.ask("thread/resume", own)["result"] == OPENED
    assert screen.ask("thread/turns/list", own)["result"] == empty
    assert screen.ask("turn/interrupt", own)["error"]["message"] == codex_terminal.BUSY
    # before the thread is open
    session.thread = session.first = None
    for method in ("initialize", "model/list"):
        assert screen.ask(method, {})["error"]["message"] == codex_terminal.BUSY
    screen.close()
    wait_for(lambda: served.endpoint.tap.clients == [])


def test_what_a_person_types_goes_to_the_sessions_worker(served: Served) -> None:
    """A client starts no turn: its text, a shorter and a new conversation are the worker's; a text during a turn is
    refused in the form that lets the client keep it."""
    screen, session, own = served.screen(), served.session, {"threadId": THREAD}
    text = {"input": [{"type": "text", "text": "do it"}], "model": "other", "approvalPolicy": "never"}
    for number, (method, params, kind, typed) in enumerate(
        (
            ("turn/start", {**own, **text}, "prompt", "do it"),
            ("thread/compact/start", own, "compact", ""),
            ("thread/start", {"model": "other", "cwd": "/"}, "renew", ""),
        ),
        start=1,
    ):
        screen.send({"id": method, "method": method, "params": params})
        wait_for(lambda number=number: len(session.typed) == number)
        assert (session.typed[-1].kind, session.typed[-1].text) == (kind, typed)
        session.typed[-1].done({"ok": number})
        assert screen.message() == {"id": method, "result": {"ok": number}}
    screen.send({"id": "x", "method": "turn/start", "params": {**own, **text}})
    wait_for(lambda: len(session.typed) == 4)
    session.typed[-1].done(None)
    assert screen.message()["error"]["message"] == codex_terminal.BUSY
    session.takes = False
    assert screen.ask("turn/start", {**own, **text})["error"]["message"] == codex_terminal.BUSY
    picture = screen.ask("turn/start", {**own, "input": [{"type": "localImage", "path": "/x"}]})
    assert picture["error"]["message"].startswith("Only text")
    steer = screen.ask("turn/steer", own)["error"]
    assert (steer["message"], steer["data"]["codexErrorInfo"]) == (
        codex_terminal.RUNNING,
        {"activeTurnNotSteerable": {"turnKind": "review"}},
    )
    assert served.pipe.written == []
    screen.close()


def test_a_typed_text_is_as_long_as_a_prompt_and_a_longer_one_is_refused_with_its_reason(served: Served) -> None:
    screen, session = served.screen(), served.session

    def start(text: str) -> dict[str, Any]:
        return {"threadId": THREAD, "input": [{"type": "text", "text": text}]}

    longest = "漢" * codex_terminal.MAX_TYPED
    answer = screen.ask("turn/start", start(f"{longest}x"))
    assert answer["error"] == {"code": codex_terminal.INVALID_CODE, "message": codex_terminal.TOO_LONG}
    assert session.typed == []  # refused before the session took it
    screen.send({"id": "fits", "method": "turn/start", "params": start(longest)})
    wait_for(lambda: len(session.typed) == 1)
    assert session.typed[0].text == longest
    screen.close()


def test_the_socket_lets_the_sessions_account_through_under_the_services_umask(terminal_sockets: str) -> None:
    """The control service runs with ``UMask=0077``; the client is no root and passes both directories."""
    sockets = Path(terminal_sockets, "terminal")
    endpoint = Endpoint(f"{sockets}/x/app.sock", 20000, Tap(Pipe()), Session(), chown=lambda _path, _uid: None)
    before = os.umask(0o077)
    try:
        endpoint.open()
    finally:
        os.umask(before)
    modes = [path.stat().st_mode & 0o777 for path in (sockets, sockets / "x", sockets / "x" / "app.sock")]
    endpoint.close()
    assert modes == [0o711, 0o711, 0o600]


def test_only_the_sessions_own_account_and_a_few_screens_are_taken(served: Served) -> None:
    def refused() -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(5)
        connection.connect(served.path)
        with contextlib.suppress(ConnectionResetError):
            assert connection.recv(1) == b""
        connection.close()

    assert os.stat(served.path).st_mode & 0o777 == 0o600
    served.endpoint.peer_uid = lambda _: 20001
    refused()

    def unknown(_connection: socket.socket) -> int:
        raise OSError("no credentials")

    served.endpoint.peer_uid = unknown
    refused()
    served.endpoint.peer_uid = lambda _: 20000
    screens = [served.screen() for _ in range(codex_terminal.MAX_CLIENTS)]
    wait_for(lambda: len(served.endpoint.tap.clients) == codex_terminal.MAX_CLIENTS)
    refused()
    served.endpoint.close()
    assert not os.path.exists(served.path)
    for screen in screens:
        with pytest.raises((EOFError, ConnectionResetError)):
            screen.message()
        screen.close()


def test_a_connection_without_a_handshake_holds_a_place_and_ends_with_the_socket(served: Served) -> None:
    halves = []
    for _ in range(codex_terminal.MAX_CLIENTS + 1):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(5)
        connection.connect(served.path)
        halves.append(connection)
    assert halves.pop().recv(1) == b""  # no place is left
    assert served.endpoint.tap.clients == []
    served.endpoint.close()
    for connection in halves:
        with contextlib.suppress(ConnectionResetError):
            assert connection.recv(1) == b""
        connection.close()
    wait_for(lambda: served.endpoint._served == set())


def test_the_kernel_names_the_peers_account(monkeypatch: pytest.MonkeyPatch) -> None:
    left, right = socket.socketpair()
    if hasattr(socket, "SO_PEERCRED"):
        assert codex_terminal._peer_uid(left) == os.getuid()
        monkeypatch.delattr(socket, "SO_PEERCRED")
    assert codex_terminal._peer_uid(left) == -1
    left.close()
    right.close()


def test_a_socket_that_cannot_be_opened_is_the_callers_error(terminal_sockets: str) -> None:
    def refused(_path: str, _uid: int) -> None:
        raise OSError("read-only")

    endpoint = Endpoint(f"{terminal_sockets}/x/app.sock", 20000, Tap(Pipe()), Session(), chown=refused)
    with pytest.raises(OSError, match="read-only"):
        endpoint.open()
    endpoint.close()  # nothing is open: nothing happens
    default = Endpoint("x", os.getuid(), Tap(Pipe()), Session())
    target = Path(terminal_sockets, "own")
    target.touch()
    if os.getuid() == os.getgid():
        default.chown(str(target), os.getuid())
    left, right = socket.socketpair()
    assert default.peer_uid(left) in (os.getuid(), -1)
    left.close()
    right.close()


# --------------------------------------------------------------------------------------------------------------- pane


@dataclass
class Protocol:
    """``CodexStdioSession`` as far as the pane reads it."""

    opened: dict[str, Any] = field(default_factory=lambda: dict(OPENED))
    initialized: dict[str, Any] = field(default_factory=lambda: {"userAgent": "x"})
    recorded: bool = True

    def interrupt(self) -> InterruptResult:
        return InterruptResult()


def shown(launch: dict[str, Any]) -> str:
    """The conversation the client of a launch file shows: ``resume <conversation> --remote <socket>``."""
    command, conversation, option, place = launch["argv"][-4:]
    assert (command, option, place) == ("resume", "--remote", f"unix://{unit.terminal_socket(SESSION)}")
    return str(conversation)


def pane(tmp_path: Path, sockets: str, runner: TmuxRunner, **changes: Any) -> terminal_pane.SessionTerminal:
    base = tmp_path / "srv" / SESSION
    base.mkdir(parents=True, exist_ok=True)
    values: dict[str, Any] = {
        "session_id": SESSION,
        "base": str(base),
        "uid": 20000,
        "spec": unit.SessionSpec(SESSION, "", "/usr/bin/python3", "/usr/lib/python3/lib-dynload", (), agent="codex"),
        "server": tmux.Tmux(socket="/run/t.sock", run=runner, scope=False),
        "launch_dir": str(tmp_path / "launch"),
        "sockets": sockets,
        "helper": ("/usr/bin/python3", "/opt/tmux.py"),
        "chown": lambda _path, _uid: None,
        "queue": lambda _typed: True,
    }
    return terminal_pane.SessionTerminal(**{**values, **changes})


def test_the_pane_exists_from_the_start_and_shows_the_conversation(
    tmp_path: Path, terminal_sockets: str, tmux_runner: TmuxRunner
) -> None:
    handed: list[Typed] = []

    def queue(typed: Typed) -> bool:
        handed.append(typed)
        return True

    found = pane(tmp_path, terminal_sockets, tmux_runner, queue=queue)
    assert (found.interrupt(), found.opened(), found.initialized(), found.recorded()) == (False, None, None, False)
    assert found.open_pane()
    argv = tmux_runner.calls[0]
    assert argv[-5:] == ["-I", "/opt/tmux.py", "attend", f"s-{SESSION}", found.launch_file]
    assert not os.path.exists(found.launch_file)  # nothing to show before the conversation is open
    protocol = Protocol()
    assert found.serve(protocol, Tap(Pipe()), THREAD)  # type: ignore[arg-type]
    launch = json.loads(Path(found.launch_file).read_text())
    assert (shown(launch), launch["status"], launch["env"]) == (THREAD, found.status_file, {})
    assert f"--unit=agent-terminal-{SESSION}" in launch["argv"]
    base = Path(found.base)
    assert (base / unit.TERMINAL_CONFIG_SOURCE).read_text() == terminal_pane.CONFIG
    assert (base / unit.TERMINAL_DIR / unit.CODEX_CONFIG_TARGET).read_text() == ""
    assert (found.interrupt(), found.opened(), found.initialized(), found.recorded()) == (
        True,
        OPENED,
        {"userAgent": "x"},
        True,
    )
    typed = Typed("prompt", "x", lambda _answer: None)
    assert found.submit(typed)
    assert handed == [typed]
    found.follow(SECOND_THREAD)
    assert shown(json.loads(Path(found.launch_file).read_text())) == SECOND_THREAD
    found.follow("no thread")  # keeps the last one
    assert shown(json.loads(Path(found.launch_file).read_text())) == SECOND_THREAD
    assert not found.left()
    Path(found.status_file).write_text("3\n")
    assert not found.left()  # a client that failed starts again
    Path(found.status_file).write_text("0\n")
    assert found.left()
    found.close()
    found.close()
    assert tmux_runner.subcommands().count("kill-session") == 1
    assert not os.path.exists(found.launch_file)
    assert not os.path.exists(found.status_file)
    assert os.listdir(terminal_sockets) == []
    # nothing opens any more
    assert not found.open_pane()
    assert not found.serve(protocol, Tap(Pipe()), THREAD)  # type: ignore[arg-type]
    found.follow(THREAD)
    assert not os.path.exists(found.launch_file)
    # the next launch of the same session finds its directory as it is
    again = pane(tmp_path, terminal_sockets, tmux_runner)
    assert again.open_pane()
    assert again.open_pane()  # a pane that vanished keeps its status file
    assert again.serve(protocol, Tap(Pipe()), THREAD)  # type: ignore[arg-type]
    again.close()


def test_a_pane_or_a_socket_that_fails_never_ends_the_work(
    tmp_path: Path, terminal_sockets: str, tmux_runner: TmuxRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    tmux_runner.codes["new-session"] = 1
    found = pane(tmp_path, terminal_sockets, tmux_runner)
    assert not found.open_pane()
    assert not found.serve(Protocol(), Tap(Pipe()), "no thread")  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert "terminal of a session not opened" in err
    assert "terminal of a session not served" in err
    tmux_runner.codes["kill-session"] = 1
    found.close()
    never = pane(tmp_path, terminal_sockets, tmux_runner)
    never.close()  # closed before anything was opened


def test_a_setup_that_fails_leaves_nothing_behind_and_is_tried_again(
    tmp_path: Path,
    terminal_sockets: str,
    tmux_runner: TmuxRunner,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused = {unit.TERMINAL_DIR: "the client's directory", unit.TERMINAL_SOCKET: "the socket"}

    def chown(path: str, _uid: int) -> None:
        reason = refused.pop(os.path.basename(path), None)  # each place refuses once
        if reason is not None:
            raise OSError(reason)

    def full(*_args: Any) -> None:
        raise OSError("no space left")

    found = pane(tmp_path, terminal_sockets, tmux_runner, chown=chown)
    assert found.open_pane()
    assert found.ready()  # no conversation yet: nothing is missing
    found.follow(SECOND_THREAD)
    home = Path(found.base) / unit.TERMINAL_DIR
    assert not found.serve(Protocol(), Tap(Pipe()), THREAD)  # type: ignore[arg-type]
    assert not home.exists()  # a half-made one would be taken as it is
    assert not found.ready()
    assert home.exists()
    assert os.listdir(f"{terminal_sockets}/{SESSION}") == []
    assert not os.path.exists(found.launch_file)
    assert found.ready()
    assert shown(json.loads(Path(found.launch_file).read_text())) == THREAD
    assert capsys.readouterr().err.count("terminal of a session not served") == 1  # said once, not with every attempt
    with monkeypatch.context() as patched:
        patched.setattr(tmux, "write_launch", full)
        found.follow(SECOND_THREAD)
        assert not found.ready()
    assert shown(json.loads(Path(found.launch_file).read_text())) == THREAD
    assert found.ready()
    assert shown(json.loads(Path(found.launch_file).read_text())) == SECOND_THREAD
    found.follow("no thread")
    assert found.ready()  # the last conversation stays, nothing is tried again
    found.close()
    assert found.ready()
    assert os.listdir(terminal_sockets) == []


# -------------------------------------------------------------------------------------------------- the whole session


class Program(FakeTransport):
    """The scripted app server with threads in the platform's form, a new conversation and a shorter one."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.threads = [THREAD, SECOND_THREAD]
        self.thread = ""
        self.compacts: list[dict[str, Any]] = []
        """The messages after an accepted compaction; an ``error`` among them is the answer itself."""
        self.fail_renew = False

    def write(self, data: bytes) -> None:
        message = json.loads(data)
        method, request_id = message.get("method"), message.get("id")
        if method == "thread/start" and not (self.thread and self.fail_renew):
            if self.listed is not None and not self.thread:
                self.listed()
            self.thread = self.threads.pop(0)
            self.requests.append(message)
            self.say({"id": request_id, "result": {"thread": {"id": self.thread}}})
        elif method == "thread/start":
            self.say({"id": request_id, "error": {"code": -1, "message": "no"}})
        elif method == "thread/compact/start":
            self.requests.append(message)
            first, *rest = self.compacts
            self.say({"id": request_id, **first}, *rest)
        else:
            super().write(data)

    def say(self, *answers: dict[str, Any]) -> None:
        with self.condition:
            self.messages.extend(json.dumps(answer).encode() + b"\n" for answer in answers)
            self.condition.notify_all()


@dataclass
class Launcher(FakeLauncher):
    program: Program | None = None

    def __call__(self, argv: Any, env: Any) -> FakeUnitProcess:
        self.calls.append((list(argv), dict(env)))
        self.program = Program(self.fail_start, self.on_turn, self.listed)
        self.process = FakeUnitProcess(self.program)
        return self.process


@dataclass
class Running:
    manager: sessions.SessionManager
    context: ControlContext
    launcher: Launcher
    socket: str

    @property
    def program(self) -> Program:
        assert self.launcher.program is not None
        return self.launcher.program

    def screen(self) -> Screen:
        return Screen.at(self.socket)

    def states(self) -> list[str]:
        return [body["state"] for body in records(self.context, "session.state")]


@pytest.fixture
def window(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_paths: sessions.Paths,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Running]:
    """A window of the second program: its main session has no first prompt and waits in its terminal."""
    monkeypatch.setattr(codex_terminal, "_peer_uid", lambda _connection: 20000)
    launcher = Launcher()
    enable(manager, launcher)
    manager.create(codex_request(initial_prompt=None))
    assert manager.start(SESSION)
    wait_for(lambda: state_of(context) == "prompt_delivering")
    yield Running(manager, context, launcher, f"{session_paths.terminal_sockets}/{SESSION}/{unit.TERMINAL_SOCKET}")
    if state_of(context) not in ("failed", "stopped"):
        manager.stop(SESSION)


def test_a_window_waits_in_its_terminal_and_runs_what_a_person_types(
    window: Running, tmux_runner: TmuxRunner, fake_system: FakeSystem
) -> None:
    """The same states as the first program's window: ``prompt_delivering`` without a prompt, ``prompt_accepted`` with
    the typed one, though the runner registered none, ``idle`` after its turn."""
    assert window.manager.waits_fresh(SESSION)
    assert not window.manager.waits_resumed(SESSION)
    assert "new-session" in tmux_runner.subcommands()
    screen = window.screen()
    assert screen.ask("thread/resume", {"threadId": THREAD})["result"] == {"thread": {"id": THREAD}}
    text = [{"type": "text", "text": "Show the tree."}]
    answer = screen.ask("turn/start", {"threadId": THREAD, "input": text})
    assert answer["result"] == {"turn": {"id": "turn-1"}}
    wait_for(lambda: state_of(window.context) == "idle")
    assert not window.manager.waits_fresh(SESSION)
    assert window.states()[-3:] == ["prompt_delivering", "prompt_accepted", "idle"]
    turns = [item["params"] for item in window.program.requests if item.get("method") == "turn/start"]
    assert [turn["input"][0]["text"] for turn in turns] == ["Show the tree."]
    assert [body["text"] for body in records(window.context, "session.output")] == ["answer 1"]
    screen.close()
    window.manager.stop(SESSION)
    assert "kill-session" in tmux_runner.subcommands()
    assert not os.path.exists(window.socket)


def test_a_person_begins_a_new_conversation(window: Running, session_paths: sessions.Paths) -> None:
    screen = window.screen()
    assert screen.ask("thread/start", {"cwd": "/"})["result"] == {"thread": {"id": SECOND_THREAD}}
    session = window.context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == SECOND_THREAD
    launch = json.loads(Path(session_paths.launch_dir, f"{SESSION}.terminal.json").read_text())
    assert shown(launch) == SECOND_THREAD
    screen.close()


@pytest.mark.parametrize("state", ["prompt_delivering", "idle"])
def test_a_new_conversation_is_reported_at_once_and_not_lost_by_a_suspend(window: Running, state: str) -> None:
    """The suspend names no conversation: without a record of its own the runner would keep the former one and a wake
    in another VM would continue that."""
    screen = window.screen()
    if state == "idle":
        assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "go"}]})
        wait_for(lambda: state_of(window.context) == "idle")
    before = len(records(window.context, "session.state"))
    assert "result" in screen.ask("thread/start", {})
    window.manager.stop(SESSION, "suspended")
    screen.close()
    renewed, suspended = records(window.context, "session.state")[before:]
    assert (renewed["state"], renewed["claude_session_id"]) == (state, SECOND_THREAD)
    assert suspended["state"] == "suspended"
    window.manager.create(codex_request(initial_prompt=None, resume_claude_session_id=renewed["claude_session_id"]))
    assert window.manager.start(SESSION)
    wait_for(lambda: state_of(window.context) == "prompt_delivering")
    methods = [item.get("method") for item in window.program.requests]
    assert "thread/start" in methods
    assert "thread/resume" not in methods  # neither the former conversation nor one the program kept no file of


def test_a_conversation_of_the_start_is_named_by_the_next_state_and_one_a_person_began_at_once(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    enable(manager, Launcher())
    manager.create(codex_request())
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "agent_starting")
    before = len(records(context, "session.state"))
    manager._codex_thread(SESSION, THREAD)
    assert len(records(context, "session.state")) == before
    manager._codex_thread(SESSION, SECOND_THREAD, renewed=True)
    [body] = records(context, "session.state")[before:]
    assert (body["state"], body["claude_session_id"]) == ("agent_starting", SECOND_THREAD)


@pytest.mark.parametrize("fails", ["socket", "launch file"])
def test_a_terminal_that_could_not_be_set_up_is_set_up_again_while_the_session_goes_on(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_paths: sessions.Paths,
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
) -> None:
    """A setup that fails once must not leave a pane that says for ever that the session starts."""
    monkeypatch.setattr(codex_terminal, "_peer_uid", lambda _connection: 20000)
    refused = [OSError("no space left")]
    owner: Any = Endpoint if fails == "socket" else tmux
    name = "open" if fails == "socket" else "write_launch"
    real = getattr(owner, name)

    def once(*args: Any) -> None:
        if refused:
            raise refused.pop()
        real(*args)

    monkeypatch.setattr(owner, name, once)
    enable(manager, Launcher())
    manager.create(codex_request(initial_prompt=None))
    assert manager.start(SESSION)
    wait_for(lambda: state_of(context) == "prompt_delivering")
    launch = Path(session_paths.launch_dir, f"{SESSION}.terminal.json")
    wait_for(launch.exists)
    assert refused == []
    assert shown(json.loads(launch.read_text())) == THREAD
    screen = Screen.at(f"{session_paths.terminal_sockets}/{SESSION}/{unit.TERMINAL_SOCKET}")
    assert screen.ask("thread/resume", {"threadId": THREAD})["result"] == {"thread": {"id": THREAD}}
    screen.close()
    assert state_of(context) == "prompt_delivering"
    manager.stop(SESSION)


def test_a_new_conversation_the_program_refuses_ends_the_session(window: Running) -> None:
    window.program.fail_renew = True
    screen = window.screen()
    screen.send({"id": 1, "method": "thread/start", "params": {}})
    assert screen.message()["error"]["message"] == codex_terminal.BUSY  # before the protocol closes the connection
    wait_for(lambda: state_of(window.context) == "failed")
    screen.close()


def _turn(status: str) -> list[dict[str, Any]]:
    turn = {"id": "compact-1", "status": status}
    return [
        {"result": {}},
        {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "compact-1"}}},
        {"method": "turn/completed", "params": {"threadId": THREAD, "turn": turn}},
    ]


@pytest.mark.parametrize(
    ("said", "answered", "noted"),
    [
        (_turn("completed"), True, True),
        (_turn("interrupted"), True, False),
        (_turn("failed"), True, False),
        ([{"error": {"code": -1, "message": "nothing to compact"}}], False, False),
    ],
    ids=["done", "interrupted", "failed", "refused"],
)
def test_a_person_shortens_the_conversation(
    window: Running, monkeypatch: pytest.MonkeyPatch, said: list[dict[str, Any]], answered: bool, noted: bool
) -> None:
    compacted: list[str] = []
    monkeypatch.setattr(window.manager, "compacted", compacted.append)
    window.program.compacts = said
    screen = window.screen()
    assert ("result" in screen.ask("thread/compact/start", {"threadId": THREAD})) is answered
    # the conversation goes on
    assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "next"}]})
    wait_for(lambda: state_of(window.context) == "idle")
    assert compacted == ([SESSION] if noted else [])
    # journaled as the first program's hooks do it: only a finished one tells the hub that the conversation fits again
    hooks = [body for body in records(window.context, "session.hook") if body["event"].endswith("Compact")]
    events = ["PreCompact", "PostCompact"] if noted else ["PreCompact"]
    assert hooks == [{"event": event, "decision": "none"} for event in events]
    screen.close()


@pytest.mark.parametrize(
    ("said", "answers"),
    [
        ([{"result": []}], [None]),
        (
            [
                *_turn("failed")[:2],
                {"method": "response.failed", "params": {"threadId": THREAD, "turnId": "compact-1"}},
            ],
            [{}],
        ),
    ],
    ids=["no answer", "after it was accepted"],
)
def test_a_broken_compaction_ends_the_session(
    window: Running, said: list[dict[str, Any]], answers: list[dict[str, Any] | None]
) -> None:
    """The client gets one answer, never a second one, and the protocol that ended with it ends the session."""
    window.program.compacts = said
    terminal = window.manager._codex[SESSION].terminal
    assert terminal is not None
    given: list[dict[str, Any] | None] = []
    assert terminal.submit(Typed("compact", "", given.append))
    wait_for(lambda: state_of(window.context) == "failed")
    assert given == answers


def test_the_first_look_at_a_pane_finds_its_launch(window: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    """The watch looks at once: a look before the launch is known would end it, and nobody would see the person leave
    or the pane vanish."""
    looks: list[float | None] = []

    def watch(_key: object, look: Callable[[], float | None]) -> None:
        looks.append(look())

    monkeypatch.setattr(window.manager, "_watch_in", watch)
    first = window.program
    assert window.manager.reload(SESSION, (), "The tools changed.")
    wait_for(lambda: window.launcher.program is not first)
    assert looks == [max(window.manager.tmux_check, window.manager.watch_interval)]


def test_a_worker_told_to_stop_takes_nothing_more_from_the_terminal(window: Running) -> None:
    running = window.manager._codex[SESSION]
    assert running.terminal is not None
    protocol = running.protocol
    assert protocol is not None
    answers: list[Any] = []
    stopped = sessions._CodexRunning(running.start, [], {})
    stopped.stop.set()
    for kind in ("prompt", "compact"):
        window.manager._typed(SESSION, protocol, Typed(kind, "x", answers.append), stopped)
    assert answers == [None, None]
    window.manager.stop(SESSION)
    assert running.terminal.submit(Typed("prompt", "x", answers.append)) is False


@pytest.mark.parametrize("end", ["suspend", "reload", "the program ended", "failed", "the control process closes"])
def test_a_person_is_told_of_a_text_that_was_not_taken(
    window: Running, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """The worker holds the text while the session waits for its tools; the terminal that closes says first that it was
    not taken, so the client keeps the text."""
    held, ended = threading.Event(), threading.Event()

    def listed(_session_id: str, running: sessions._CodexRunning, _process: Any) -> bool:
        held.set()
        (ended if end == "the program ended" else running.stop).wait(5)
        return not ended.is_set()

    monkeypatch.setattr(window.manager, "_orchestrator_listed", listed)
    screen = window.screen()
    text = [{"type": "text", "text": "Typed."}]
    screen.send({"id": 1, "method": "turn/start", "params": {"threadId": THREAD, "input": text}})
    assert held.wait(5)
    if end == "suspend":
        window.manager._codex[SESSION].settle_until = window.manager.monotonic() + 60  # a pause after an interrupt
        window.manager.suspend_piped(SESSION)
    elif end == "reload":
        assert window.manager.reload(SESSION, (), "The tools changed.")
    elif end == "failed":
        assert window.manager.fail_running(SESSION, "hook_unavailable")
    elif end == "the control process closes":
        window.manager.close()
    else:
        ended.set()
    while (answer := screen.message()).get("id") != 1:
        pass
    assert answer["error"]["message"] == codex_terminal.BUSY
    screen.close()


def test_a_closing_terminal_waits_for_no_screen_and_says_what_it_owes() -> None:
    """The refusal reaches a screen that reads; the caller, which may hold the sessions' lock, waits for none."""
    left, right = socket.socketpair()
    client = Client(left, 1)
    tap = Tap(Pipe(), before_close=lambda: client.send(b"refused"))
    tap.join(client)
    tap.close()  # nobody writes or reads
    assert not client.closed
    client.finish()  # again: nothing changes
    client.send(b"late")
    writer = threading.Thread(target=client.write_loop, daemon=True)
    writer.start()
    screen = Screen(right)
    assert screen.frame() == (1, b"refused")
    with pytest.raises(EOFError):
        screen.exact(1)
    writer.join(5)
    assert not writer.is_alive()
    client.finish()  # closed already
    right.close()


def test_a_closing_terminal_gives_a_slow_screen_a_bounded_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_terminal, "SEND_SECONDS", 0.0)
    left, right = socket.socketpair()
    client, screen = Client(left, 1), Screen(right)
    client.send(b"first")
    client.send(b"second")
    client.finish()
    client.write_loop()
    assert client.closed
    assert screen.frame() == (1, b"first")
    with pytest.raises(EOFError):
        screen.exact(1)
    right.close()


def test_a_turn_that_breaks_off_before_its_answer_is_refused(window: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_named: Any) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(window.manager, "_codex_run", broken)
    terminal = window.manager._codex[SESSION].terminal
    assert terminal is not None
    answers: list[Any] = []
    assert terminal.submit(Typed("prompt", "Typed.", answers.append))
    wait_for(lambda: state_of(window.context) == "failed")
    assert answers == [None]


def test_a_request_is_open_until_its_answer_was_sent(window: Running) -> None:
    """A suspend between the two would close the terminal before the answer."""
    running = window.manager._codex[SESSION]
    assert running.terminal is not None
    open_then: list[int] = []
    sent = threading.Event()

    def done(_answer: dict[str, Any] | None) -> None:
        open_then.append(len(running.typed or ()))
        sent.set()

    assert running.terminal.submit(Typed("renew", "", done))
    assert sent.wait(5)
    wait_for(lambda: running.typed == [])
    assert open_then == [1]


def test_a_pause_after_an_interrupt_comes_before_a_new_conversation_that_waits(
    window: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person is told that it was not taken, and the program never began it."""
    running, reached = window.manager._codex[SESSION], threading.Event()
    assert running.terminal is not None
    settle, renew = window.manager._settle, running.protocol.renew  # type: ignore[union-attr]

    def held(found: sessions._CodexRunning) -> None:
        reached.set()
        settle(found)

    def begun() -> Any:
        found = renew()
        reached.set()
        return found

    monkeypatch.setattr(window.manager, "_settle", held)
    monkeypatch.setattr(running.protocol, "renew", begun)
    running.settle_until = window.manager.monotonic() + 60
    answers: list[Any] = []
    assert running.terminal.submit(Typed("renew", "", answers.append))
    assert reached.wait(5)
    program = window.program
    window.manager.suspend_piped(SESSION)
    assert answers == [None]
    assert [item["method"] for item in program.requests].count("thread/start") == 1
    assert state_of(window.context) == "suspended"


def test_a_new_conversation_the_program_began_is_never_refused(
    window: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = window.manager._codex[SESSION]
    assert running.terminal is not None
    renew = running.protocol.renew  # type: ignore[union-attr]
    began, go = threading.Event(), threading.Event()

    def slow() -> Any:
        found = renew()
        began.set()
        go.wait(5)
        return found

    monkeypatch.setattr(running.protocol, "renew", slow)
    answers: list[Any] = []
    assert running.terminal.submit(Typed("renew", "", answers.append))
    assert began.wait(5)
    running.settle_until = window.manager.monotonic() + 60  # an interrupt is noted before the program answers it
    with pytest.raises(sessions.SessionError, match="state_conflict"):
        window.manager.suspend_piped(SESSION)
    assert window.manager.reload(SESSION, (), "The tools changed.") is False
    assert answers == []
    go.set()
    wait_for(lambda: answers == [{"thread": {"id": SECOND_THREAD}}] and not running.typed)
    session = window.context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == SECOND_THREAD
    window.manager.suspend_piped(SESSION)
    assert state_of(window.context) == "suspended"


def test_the_second_program_takes_the_longest_prompt_of_the_platform(window: Running) -> None:
    """Registered or typed: every text the contract takes becomes a turn, whatever its characters take in the program's
    line, with its sender line; a text past that is refused and the session goes on."""
    longest = "\u0001漢" * (codex_terminal.MAX_TYPED // 2)
    speaker = "s" * 2048
    PromptRegistry(window.context.journal, window.context.state).register(SESSION, FOLLOW_UP, longest, speaker)
    assert window.manager.submit_codex(SESSION, FOLLOW_UP, longest) is True
    wait_for(lambda: state_of(window.context) == "idle")
    screen = window.screen()
    refused = screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": f"{longest}x"}]})
    assert refused["error"]["message"] == codex_terminal.TOO_LONG
    assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": longest}]})
    wait_for(lambda: len(records(window.context, "session.output")) == 2)
    turns = [item["params"] for item in window.program.requests if item.get("method") == "turn/start"]
    assert [turn["input"][0]["text"] for turn in turns] == [f"{longest}\n\n{speaker}", longest]
    screen.close()


@pytest.mark.parametrize(
    ("end", "state", "reason"),
    [
        ({"main_exit": "killed 9/KILL", "unit_result": "oom-kill"}, "failed", "oom"),
        ({"main_exit": "killed 9/KILL"}, "failed", "agent_exited"),
        ({"main_exit": "killed 9/KILL"}, "failed", "agent_start_failed"),
        ({"runtime_limit": True}, "suspended", None),
    ],
    ids=["oom", "killed", "killed within the start window", "at its limit"],
)
def test_a_unit_that_ends_under_a_client_is_reported_by_the_worker_not_as_a_person_leaving(
    window: Running, fake_system: FakeSystem, end: dict[str, str | bool], state: str, reason: str | None
) -> None:
    """systemd stops the client with the session's unit and answers 0 for it. The unit's own end decides: its reason,
    or the rest of an idle session at its runtime limit."""
    screen = window.screen()
    assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "go"}]})
    wait_for(lambda: state_of(window.context) == "idle")
    screen.close()
    window.manager._write_meta(SESSION, {**window.manager._meta(SESSION), "rest_at_limit": True})
    fake_system.ends[UNIT] = end
    if reason == "oom":
        fake_system.oom.add(UNIT)
    fake_system.inactive.add(UNIT)
    running = window.manager._codex[SESSION]
    assert running.terminal is not None
    Path(running.terminal.status_file).write_text("0\n")
    wait_for(lambda: len(fake_system.active_checked) >= 3)
    assert (state_of(window.context), running.left) == ("idle", False)
    if reason != "agent_start_failed":
        running.started -= sessions.START_WINDOW_SECONDS
    window.program.close()  # the program's pipes end with its unit
    wait_for(lambda: state_of(window.context) == state)
    last = records(window.context, "session.state")[-1]
    assert (last["state"], last.get("reason")) == (state, reason)
    if reason is not None:
        assert end.items() <= last["details"].items()


def test_a_client_that_ends_a_moment_before_its_unit_is_no_person_leaving(
    window: Running, fake_system: FakeSystem
) -> None:
    """systemd stops the client first while the unit it is bound to still counts as active: one look does not end the
    session, and an ended program is no longer asked for."""
    running = window.manager._codex[SESSION]
    terminal = running.terminal
    assert terminal is not None
    assert window.manager._watcher is not None
    window.manager._watcher.close()  # the looks are this test's
    Path(terminal.status_file).write_text("0\n")
    look = partial(window.manager._terminal_pass, SESSION, terminal)
    assert (look(), running.left) == (window.manager.watch_interval, True)
    fake_system.inactive.add(UNIT)
    assert look() == window.manager.watch_interval
    asked = len(fake_system.active_checked)
    process, running.unit_process = running.unit_process, None
    assert look() == window.manager.watch_interval
    running.unit_process = process
    assert len(fake_system.active_checked) == asked
    assert state_of(window.context) == "prompt_delivering"


@pytest.mark.parametrize("ends", [True, False], ids=["it ends with its pipes", "it is stopped"])
@pytest.mark.parametrize("case", [(0.0, "agent_start_failed"), (sessions.START_WINDOW_SECONDS, "agent_exited")])
def test_a_client_the_person_left_ends_the_session_as_in_the_first_programs_pane(
    window: Running,
    fake_system: FakeSystem,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[float, str],
    ends: bool,
) -> None:
    """Within the start window a start that failed, later an exit, each with systemd's account of the unit, also when
    the program outlives its pipes."""
    earlier, reason = case
    unit_end: dict[str, str | bool] = {"main_exit": "exited 0/SUCCESS", "unit_result": "success"}
    fake_system.ends[UNIT] = unit_end
    running = window.manager._codex[SESSION]
    assert running.terminal is not None
    running.started -= earlier
    if not ends:
        monkeypatch.setattr(FakeUnitProcess, "poll", lambda _process: None)
        window.manager.leave_seconds = 0.01
    Path(running.terminal.status_file).write_text("0\n")
    wait_for(lambda: state_of(window.context) == "failed")
    last = records(window.context, "session.state")[-1]
    assert last["reason"] == reason
    assert last["details"] == {"exit_status": 0, "run_seconds": last["details"]["run_seconds"], **unit_end}
    assert 0 <= last["details"]["run_seconds"] - earlier < 8
    wait_for(lambda: UNIT in fake_system.stopped)


def test_a_terminal_left_while_its_run_was_replaced_reports_no_end(window: Running) -> None:
    running = window.manager._codex[SESSION]
    assert window.manager.reload(SESSION, (), "The tools changed.")
    window.manager._terminal_left(SESSION, running)
    assert state_of(window.context) == "prompt_delivering"
    window.manager._terminal_left(SESSION, sessions._CodexRunning(running.start, [], {}))  # without a worker
    assert state_of(window.context) == "prompt_delivering"


def test_a_pane_that_vanished_is_opened_again(window: Running, tmux_runner: TmuxRunner) -> None:
    before = tmux_runner.subcommands().count("new-session")
    tmux_runner.codes["has-session"] = 1
    wait_for(lambda: tmux_runner.subcommands().count("new-session") > before)
    assert state_of(window.context) == "prompt_delivering"


def test_a_pane_that_cannot_be_opened_is_tried_after_a_growing_pause(
    window: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    running, manager = window.manager._codex[SESSION], window.manager
    terminal = running.terminal
    assert terminal is not None
    assert manager._watcher is not None
    manager._watcher.close()  # the looks are this test's
    opened = [False] * 7 + [True, False]
    monkeypatch.setattr(manager, "_pane_alive", lambda _name: False)
    monkeypatch.setattr(terminal, "open_pane", lambda: opened.pop(0))
    pause = max(manager.tmux_check, manager.watch_interval)
    looks = [manager._terminal_pass(SESSION, terminal) for _ in range(9)]
    assert looks == [pause * times for times in (2, 4, 8, 16, 32, 32, 32, 1, 2)]


def test_a_window_reloads_while_it_waits_for_its_first_prompt(window: Running) -> None:
    """The imported orchestrator's reload: the session keeps waiting, on a new thread - the old one had no turn."""
    first = window.program
    assert window.manager.reload(SESSION, (), "The tools changed.")
    wait_for(lambda: window.launcher.program is not first)
    wait_for(lambda: window.program.threads == [SECOND_THREAD])
    assert state_of(window.context) == "prompt_delivering"
    assert window.manager.waits_fresh(SESSION)
    wait_for(lambda: os.path.exists(window.socket))
    screen = window.screen()
    assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "go"}]})
    screen.close()


OLDER = "019b1e2a-7c00-7000-8000-0000000000aa"
"""A conversation the person had left for a new one before the suspend, which the runner had not read yet."""


@pytest.mark.parametrize("named", [THREAD, OLDER], ids=["its own", "an older one"])
def test_a_window_suspended_before_its_first_turn_starts_a_new_conversation(window: Running, named: str) -> None:
    window.manager.stop(SESSION, "suspended")
    assert state_of(window.context) == "suspended"
    window.manager.create(codex_request(initial_prompt=None, resume_claude_session_id=named))
    assert window.manager.start(SESSION)
    wait_for(lambda: state_of(window.context) == "prompt_delivering")
    methods = [item.get("method") for item in window.program.requests]
    assert "thread/resume" not in methods
    assert "thread/start" in methods


@pytest.mark.parametrize("wake", [THREAD, OLDER, None], ids=["resume", "resume names an older one", "reload"])
def test_a_conversation_with_turns_whose_file_is_missing_is_never_replaced(window: Running, wake: str | None) -> None:
    """The thread had a turn, but its rollout is gone: it is resumed all the same and the start fails with it, as the
    first program's does. A new conversation in its place would lose the context without a word."""
    screen = window.screen()
    assert "result" in screen.ask("turn/start", {"threadId": THREAD, "input": [{"type": "text", "text": "go"}]})
    wait_for(lambda: state_of(window.context) == "idle")
    screen.close()
    first = window.program
    if wake is not None:
        window.manager.stop(SESSION, "suspended")
        window.manager.create(codex_request(initial_prompt=None, resume_claude_session_id=wake))
        assert window.manager.start(SESSION)
    else:
        assert window.manager.reload(SESSION, (), "The tools changed.")
    wait_for(lambda: window.program is not first and len(window.program.requests) >= 3)
    methods = [item.get("method") for item in window.program.requests]
    [resumed] = [item for item in window.program.requests if item.get("method") == "thread/resume"]
    assert resumed["params"]["threadId"] == THREAD
    assert "thread/start" not in methods
    window.program.close()  # the program knows no such conversation and answers nothing here
    wait_for(lambda: state_of(window.context) == "failed")


def test_a_thread_that_cannot_be_marked_counts_as_one_with_turns(
    window: Running, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = window.context.state.session(SESSION)
    assert session is not None
    assert not window.manager._codex_resumes(session)

    def full(_session_id: str, _value: dict[str, Any]) -> None:
        raise OSError("no space left")

    with monkeypatch.context() as patched:
        patched.setattr(window.manager, "_write_meta", full)
        window.manager._codex_thread(SESSION, SECOND_THREAD)
    session = window.context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == SECOND_THREAD
    assert window.manager._codex_resumes(session)
    assert "not marked" in capsys.readouterr().err
