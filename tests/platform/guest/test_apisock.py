"""U-GST-control (api.sock): the JSON-lines protocol between the API process and the control process."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_guest import apisock
from agent_guest.apisock import MAX_LINE, ApiClient, ApiSockError, ApiSockServer, token_sha256
from agent_guest.state import StateError


class Failing(Exception):
    def __init__(self, code: str, detail: list[str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def op_echo(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    return {"args": args, "context": context}


def op_coded(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    raise Failing("not_found", [f"/{index}" for index in range(40)])


def op_plain(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    raise StateError("state_conflict")


def op_crash(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("secret detail that must not leak")


def op_numeric_code(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    error = RuntimeError("x")
    error.code = 5  # type: ignore[attr-defined]
    raise error


OPS = {"echo": op_echo, "coded": op_coded, "plain": op_plain, "crash": op_crash, "numeric": op_numeric_code}


@pytest.fixture
def sock_path(short_tmp: Path) -> Iterator[str]:
    path = str(short_tmp / "a.sock")
    server = ApiSockServer(path, OPS, "ctx")
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def exchange(path: str, *lines: bytes) -> list[dict[str, Any]]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(path)
        reader = client.makefile("rb")
        answers = []
        for line in lines:
            client.sendall(line)
            answers.append(json.loads(reader.readline()))
        reader.close()
        return answers


def test_sequential_requests_on_one_connection(sock_path: str) -> None:
    answers = exchange(
        sock_path,
        b'{"id": 1, "op": "echo", "args": {"a": 1}}\n',
        b'{"id": 2, "op": "echo"}\n',
    )
    assert answers == [
        {"id": 1, "ok": True, "result": {"args": {"a": 1}, "context": "ctx"}},
        {"id": 2, "ok": True, "result": {"args": {}, "context": "ctx"}},
    ]


@pytest.mark.parametrize(
    ("line", "answer"),
    [
        (b"{\n", {"id": None, "ok": False, "error": "request_invalid"}),
        (b"[" * 100000 + b"\n", {"id": None, "ok": False, "error": "request_invalid"}),
        (b"[1]\n", {"id": None, "ok": False, "error": "request_invalid"}),
        (b'{"id": "1", "op": "echo"}\n', {"id": None, "ok": False, "error": "request_invalid"}),
        (b'{"id": true, "op": "echo"}\n', {"id": None, "ok": False, "error": "request_invalid"}),
        (b'{"id": 1, "op": "echo", "x": 1}\n', {"id": 1, "ok": False, "error": "request_invalid"}),
        (b'{"id": 1, "op": 5}\n', {"id": 1, "ok": False, "error": "request_invalid"}),
        (b'{"id": 1, "op": "echo", "args": []}\n', {"id": 1, "ok": False, "error": "request_invalid"}),
        (b'{"id": 1, "op": "echo", "op": "x"}\n', {"id": None, "ok": False, "error": "request_invalid"}),
        (b'{"id": 1, "op": "nope"}\n', {"id": 1, "ok": False, "error": "not_found"}),
        (b'{"id": 1, "op": "plain"}\n', {"id": 1, "ok": False, "error": "state_conflict"}),
        (b'{"id": 1, "op": "crash"}\n', {"id": 1, "ok": False, "error": "unavailable"}),
        (b'{"id": 1, "op": "numeric"}\n', {"id": 1, "ok": False, "error": "unavailable"}),
    ],
)
def test_protocol_errors(
    sock_path: str, line: bytes, answer: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert exchange(sock_path, line) == [answer]
    assert "secret detail" not in json.dumps(answer)


def test_error_detail_is_bounded(sock_path: str) -> None:
    (answer,) = exchange(sock_path, b'{"id": 3, "op": "coded"}\n')
    assert answer["error"] == "not_found"
    assert answer["detail"] == [f"/{index}" for index in range(32)]


@pytest.mark.parametrize("data", [b"x" * (MAX_LINE + 1), b'{"id": 1, "op": "echo"}'])
def test_oversized_or_unterminated_line_closes(sock_path: str, data: bytes) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(sock_path)
        client.sendall(data)
        client.shutdown(socket.SHUT_WR)
        reader = client.makefile("rb")
        assert json.loads(reader.readline()) == {"id": None, "ok": False, "error": "size_exceeded"}
        assert reader.readline() == b""
        reader.close()


def test_client_round_trip_and_pool(sock_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    client = ApiClient(sock_path)
    try:
        assert client.call("echo", {"x": 1}) == {"args": {"x": 1}, "context": "ctx"}
        first = client._idle[0]
        assert client.call("echo", timeout=10) == {"args": {}, "context": "ctx"}
        assert client._idle == [first]
        with pytest.raises(ApiSockError) as error:
            client.call("coded")
        assert (error.value.code, len(error.value.detail)) == ("not_found", 32)
        with pytest.raises(ApiSockError) as error:
            client.call("plain")
        assert (error.value.code, error.value.detail) == ("state_conflict", [])
        monkeypatch.setattr(apisock, "POOL_SIZE", 1)
        extra = apisock._Connection(sock_path, 1)
        client._release(extra)
        assert client._idle == [first]
    finally:
        client.close()
    assert client._idle == []


def test_client_parallel_calls(sock_path: str) -> None:
    client = ApiClient(sock_path)
    results: list[dict[str, Any]] = []

    def worker(index: int) -> None:
        results.append(client.call("echo", {"i": index}))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    client.close()
    assert sorted(result["args"]["i"] for result in results) == list(range(20))


class Clock:
    """`clock` and `sleep` of an `ApiClient`: a sleep moves the time on, `on_sleep` runs at each one."""

    def __init__(self, on_sleep: Any = None) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self.on_sleep = on_sleep

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(len(self.slept))


def test_client_without_server(short_tmp: Path) -> None:
    """No control process at all: the call waits `RECONNECT_SECONDS` for it in steps, then it is `unavailable`."""
    time = Clock()
    client = ApiClient(str(short_tmp / "missing.sock"), clock=time.clock, sleep=time.sleep)
    with pytest.raises(ApiSockError) as error:
        client.hello()
    assert (error.value.code, error.value.detail) == ("unavailable", [apisock.NOT_SENT])
    assert sum(time.slept) == pytest.approx(apisock.RECONNECT_SECONDS)
    assert max(time.slept) == apisock.RECONNECT_STEP


def test_the_wait_for_the_control_process_never_outlasts_the_call(short_tmp: Path) -> None:
    time = Clock()
    client = ApiClient(str(short_tmp / "missing.sock"), timeout=0.625, clock=time.clock, sleep=time.sleep)
    with pytest.raises(ApiSockError):
        client.hello()
    assert time.slept == [0.25, 0.25, 0.125]


def test_a_call_waits_for_a_control_process_that_starts_again(short_tmp: Path) -> None:
    """The control process ended (2026-12-04: the VM short of memory) and `Restart=always` brings it back: the call
    that came meanwhile waits for it and goes through instead of failing the session's hook or tool."""
    path = str(short_tmp / "r.sock")
    servers: list[tuple[ApiSockServer, threading.Thread]] = []

    def back(steps: int) -> None:
        if steps == 3:  # the socket is there again after three steps
            server = ApiSockServer(path, OPS, "ctx")
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            servers.append((server, thread))

    time = Clock(back)
    client = ApiClient(path, timeout=5, clock=time.clock, sleep=time.sleep)
    try:
        assert client.call("echo", {"n": 1})["args"] == {"n": 1}
        assert len(time.slept) == 3
    finally:
        client.close()
        for server, thread in servers:
            server.shutdown()
            server.server_close()
            thread.join(5)


def fake_server(path: str, reply: bytes) -> threading.Thread:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(1)

    def serve() -> None:
        connection, _ = listener.accept()
        connection.makefile("rb").readline()
        connection.sendall(reply)
        connection.close()
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


@pytest.mark.parametrize("reply", [b"", b"{oops\n", b'{"id": 99, "ok": true, "result": {}}\n', b"[]\n"])
def test_client_refuses_broken_answers(short_tmp: Path, reply: bytes) -> None:
    path = str(short_tmp / "f.sock")
    thread = fake_server(path, reply)
    client = ApiClient(path, timeout=5)
    with pytest.raises(ApiSockError) as error:
        client.call("anything")
    assert error.value.code == "unavailable"
    assert client._idle == []
    thread.join(5)


def gone(*, half: bool, keep: list[socket.socket]) -> apisock._Connection:
    """A pooled connection whose other end went away while it was idle: closed (broken pipe on the next request) or,
    with `half`, closed for writing only (end of file instead of an answer)."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    if half:
        theirs.shutdown(socket.SHUT_WR)
        keep.append(theirs)
    else:
        theirs.close()
    connection = object.__new__(apisock._Connection)
    connection.socket = ours
    connection.reader = ours.makefile("rb")
    return connection


def test_a_restarted_control_process_fails_no_call_of_the_pool(sock_path: str) -> None:
    """HOT-42: the other end of the pooled connections started again (the `hook_handler_failed` series): the call goes
    through on a new connection, the dead ones leave the pool."""
    keep: list[socket.socket] = []
    client = ApiClient(sock_path, timeout=5)
    try:
        for n, half in enumerate((False, True)):
            client.close()
            client._release(gone(half=not half, keep=keep))
            client._release(gone(half=half, keep=keep))  # taken first: the pool hands out its newest connection
            assert client.call("echo", {"n": n})["args"] == {"n": n}
            assert len(client._idle) == 1  # the other dead one went with the emptied pool
    finally:
        client.close()
        for other in keep:
            other.close()


def test_a_pooled_connection_reset_while_idle_is_taken_for_gone(sock_path: str) -> None:
    """The other end ended with bytes it never read: the peek of the idle connection fails (connection reset) instead
    of reading the end of file. Nothing was sent on it; the call goes through on a new connection."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    ours.sendall(b"unread\n")
    theirs.close()  # with unread bytes: the kernel reports a reset to ours, not an end of file
    connection = object.__new__(apisock._Connection)
    connection.socket, connection.reader = ours, ours.makefile("rb")
    client = ApiClient(sock_path, timeout=5)
    try:
        client._release(connection)
        assert client.call("echo", {"n": 1})["args"] == {"n": 1}
        assert len(client._idle) == 1
        assert client._idle[0] is not connection
        assert ours.fileno() == -1  # the reset connection was closed
    finally:
        client.close()


def test_a_request_that_was_sent_is_never_sent_again(sock_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of HOT-42: the control process took the request on a pooled connection, ran it and ended before it
    answered. The end of file after the send is `unavailable`; the request is not sent again (an `append` must not run
    twice)."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    taken: list[bytes] = []

    def take_and_end() -> None:
        taken.append(theirs.makefile("rb").readline())
        theirs.close()

    reader = threading.Thread(target=take_and_end, daemon=True)
    reader.start()
    connection = object.__new__(apisock._Connection)
    connection.socket, connection.reader = ours, ours.makefile("rb")
    opened: list[str] = []
    real = apisock._Connection.__init__

    def counting(self: apisock._Connection, path: str, timeout: float) -> None:
        opened.append(path)
        real(self, path, timeout)

    monkeypatch.setattr(apisock._Connection, "__init__", counting)
    client = ApiClient(sock_path, timeout=5)
    client._release(connection)  # alive while idle: the peek finds nothing to read
    with pytest.raises(ApiSockError) as error:
        client.append("guest.error", {"code": "x"})
    reader.join(5)
    assert error.value.code == "unavailable"
    assert len(taken) == 1
    assert b"journal.append" in taken[0]
    assert opened == []  # no second connection, no second append
    client.close()


def test_a_send_that_fails_on_a_pooled_connection_goes_once_more(
    sock_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The send itself broke (the request did not leave): once more on a new connection."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    connection = object.__new__(apisock._Connection)
    connection.socket, connection.reader = ours, ours.makefile("rb")
    real = socket.socket.sendall

    def broken_once(self: socket.socket, data: bytes) -> None:
        if self is ours:
            raise BrokenPipeError
        real(self, data)

    monkeypatch.setattr(socket.socket, "sendall", broken_once)
    client = ApiClient(sock_path, timeout=5)
    client._release(connection)
    try:
        assert client.call("echo", {"n": 1})["args"] == {"n": 1}
    finally:
        client.close()
        theirs.close()


def test_a_new_connection_that_breaks_before_the_send_waits_for_the_control_process(
    sock_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request did not leave (the control process is ending): it waits like for a missing socket, at most the
    call's time for it, and goes through once a connection takes it."""
    real = socket.socket.sendall
    breaks = [2]

    def broken(self: socket.socket, data: bytes) -> None:
        if breaks[0] > 0:
            breaks[0] -= 1
            raise BrokenPipeError
        real(self, data)

    time = Clock()
    client = ApiClient(sock_path, timeout=5, clock=time.clock, sleep=time.sleep)
    with monkeypatch.context() as patched:
        patched.setattr(socket.socket, "sendall", broken)
        assert client.call("echo", {"n": 2})["args"] == {"n": 2}
        assert time.slept == [apisock.RECONNECT_STEP, apisock.RECONNECT_STEP]
        breaks[0] = 1000
        with pytest.raises(ApiSockError) as error:
            client.call("echo")
    client.close()
    assert error.value.code == "unavailable"
    assert error.value.detail == [apisock.NOT_SENT]  # nothing was sent


def test_a_send_that_fails_otherwise_is_unavailable_at_once(sock_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not a broken connection (an I/O error, a time-out of the send): no wait, `unavailable` without `SENT`."""

    def failing(self: socket.socket, data: bytes) -> None:
        raise TimeoutError

    time = Clock()
    client = ApiClient(sock_path, timeout=5, clock=time.clock, sleep=time.sleep)
    with monkeypatch.context() as patched:
        patched.setattr(socket.socket, "sendall", failing)
        with pytest.raises(ApiSockError) as error:
            client.call("echo")
    assert (error.value.code, error.value.detail, time.slept) == ("unavailable", [apisock.NOT_SENT], [])
    assert client._idle == []


def test_a_wait_that_broke_after_its_send_is_asked_again(short_tmp: Path) -> None:
    """`pending.wait` only reads: a connection that ended under it is replaced and the wait goes on for its rest."""
    path = str(short_tmp / "w.sock")
    asked: list[dict[str, Any]] = []
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(4)

    def serve() -> None:
        for reply in (b"", b'{"id": 2, "ok": true, "result": {"state": "answered", "answer": {"status": "ok"}}}\n'):
            connection, _ = listener.accept()
            asked.append(json.loads(connection.makefile("rb").readline()))
            if reply:
                connection.sendall(reply)
            connection.close()
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    time = Clock()
    client = ApiClient(path, timeout=5, clock=time.clock, sleep=time.sleep)
    assert client.pending_wait("p-1", "s-1", 10) == {"status": "ok"}
    thread.join(5)
    assert [item["op"] for item in asked] == ["pending.wait", "pending.wait"]
    assert asked[1]["args"]["timeout"] == pytest.approx(10 - apisock.RECONNECT_STEP)
    client.close()


def test_a_wait_whose_time_is_over_is_not_asked_again(short_tmp: Path) -> None:
    """Broken after the send when the time is over: no answer in time (None, the caller's timeout), not 'unavailable'
    - a wait for the control process before the send may have left the client too little time to read the answer."""
    path = str(short_tmp / "o.sock")
    thread = fake_server(path, b"")
    time = Clock()
    client = ApiClient(path, timeout=5, clock=time.clock, sleep=time.sleep)
    assert client.pending_wait("p-1", "s-1", 0) is None
    thread.join(5)
    assert time.slept == []


def test_a_wait_that_finds_no_control_process_is_unavailable(short_tmp: Path) -> None:
    """Nothing was sent (no control process for the whole wait): `unavailable`, never taken for an empty answer."""
    time = Clock()
    client = ApiClient(str(short_tmp / "none.sock"), timeout=5, clock=time.clock, sleep=time.sleep)
    with pytest.raises(ApiSockError) as error:
        client.pending_wait("p-1", "s-1", 3)
    assert (error.value.code, error.value.detail) == ("unavailable", [apisock.NOT_SENT])


def _serving(server: ApiSockServer, poll_interval: float) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, args=(poll_interval,), daemon=True)
    thread.start()
    return thread


def test_shutdown_ends_the_loop_without_waiting_out_its_poll_interval(short_tmp: Path) -> None:
    """`PromptShutdown`: the stop wakes the loop at once; the standard loop waited out its poll interval (0.5 s in the
    guest, here 60 s: a stop that waited for it would take a minute) after it served a request as before."""
    path = str(short_tmp / "s.sock")
    server = ApiSockServer(path, OPS, "ctx")
    thread = _serving(server, 60)
    try:
        assert exchange(path, b'{"id": 1, "op": "echo"}\n')[0]["ok"] is True
        stopping = threading.Thread(target=server.shutdown, daemon=True)
        stopping.start()
        stopping.join(5)
        assert not stopping.is_alive()
        thread.join(5)
        assert not thread.is_alive()
        # the wake of that stop is still unread: a loop that serves again drops it and goes on
        again = _serving(server, 60)
        assert exchange(path, b'{"id": 2, "op": "echo"}\n')[0]["id"] == 2
        server.shutdown()
        again.join(5)
        assert not again.is_alive()
    finally:
        server.server_close()
    server.shutdown()  # closed: nothing to wake, nothing to wait for


def test_a_loop_whose_waits_pass_without_a_request_stops_at_once(short_tmp: Path) -> None:
    server = ApiSockServer(str(short_tmp / "p.sock"), OPS, "ctx")
    try:
        thread = _serving(server, 0.01)
        thread.join(0.1)  # several waits pass without a request
        server.shutdown()
        thread.join(5)
        assert not thread.is_alive()
    finally:
        server.server_close()


def test_a_stop_before_the_loop_ends_the_loop_at_its_start(short_tmp: Path) -> None:
    server = ApiSockServer(str(short_tmp / "b.sock"), OPS, "ctx")
    try:
        server.shutdown()  # no loop yet: returns at once
        server.serve_forever(60)  # the stop requested before ends it at once
        thread = _serving(server, 0.01)  # the request was used up: a new loop serves
        server.shutdown()
        thread.join(5)
        assert not thread.is_alive()
    finally:
        server.server_close()


def test_a_server_that_cannot_bind_closes_its_wake_socket(short_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[socket.socket] = []
    real = socket.socketpair

    def recording(*args: Any) -> tuple[socket.socket, socket.socket]:
        pair = real(*args)
        made.extend(pair)
        return pair

    monkeypatch.setattr(socket, "socketpair", recording)
    with pytest.raises(FileNotFoundError):
        ApiSockServer(str(short_tmp / "missing" / "x.sock"), OPS, "ctx")
    assert len(made) == 2
    assert all(item.fileno() == -1 for item in made)


def test_token_sha256() -> None:
    assert token_sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_api_process_modules_never_load_the_journal(repo_root: Path) -> None:
    """The API process has no write path: its modules never load the journal, the state or the control process.

    (``sqlite3`` itself is not checked: coverage measurement of the subprocess loads it.)"""
    code = (
        "import sys, agent_guest.server, agent_guest.registry as r; r.api_routes(); r.mcp_tools(); r.hook_addons();"
        "print(sorted(m for m in ('agent_guest.journal', 'agent_guest.state', 'agent_guest.control')"
        " if m in sys.modules))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=repo_root)
    assert done.stdout.strip() == "[]"
