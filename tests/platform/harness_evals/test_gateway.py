"""The model gateway: the token stays in its one process (`harness_evals.gateway`)."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from harness_evals import gateway
from harness_evals.gateway import KIND_ENV, TOKEN_ENV, TOKEN_FILE_ENV, URL_ENV, Access, Gateway

TOKEN = "the-secret-token"
KEY = "dummy"


class Upstream(ThreadingHTTPServer):
    """A model API that repeats every credential it got in its answer."""

    daemon_threads = True
    status = 200
    events: list[bytes] | None = None
    """The events of a stream that ends after them, with the end of an answer or without."""
    said = b""
    seen: list[dict[str, str]]


class Echo(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        """Nothing is logged."""

    def do_POST(self) -> None:
        assert isinstance(self.server, Upstream)
        self.rfile.read(int(self.headers["content-length"]))
        given = {name.lower(): value for name, value in self.headers.items()}
        self.server.seen.append(given | {"path": self.path})
        if self.server.events is not None:
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"".join(b"event: " + name + b"\ndata: {}\n\n" for name in self.server.events))
            self.close_connection = True
            return
        echo = f"data: {given.get('x-api-key')} {given.get('authorization')}\n\ndata: end\n"
        data = self.server.said or echo.encode()
        self.send_response(self.server.status)
        self.send_header("content-length", str(len(data)))
        self.send_header("x-echo", TOKEN)
        self.send_header("request-id", "r1")
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    server = Upstream(("127.0.0.1", 0), Echo)
    server.seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def access(server: Upstream, kind: str = "api_key") -> Access:
    return Access(f"http://127.0.0.1:{server.server_address[1]}/base", TOKEN, kind)


def ask(door: Gateway, key: str = KEY, path: str = "/v1/messages?beta=true", model: object = "m1") -> tuple[int, str]:
    headers = {"authorization": f"Bearer {key}", "anthropic-version": "2023-06-01"}
    request = urllib.request.Request(door.url + path, json.dumps({"model": model}).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            assert "x-echo" not in answer.headers
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read().decode()


@pytest.mark.parametrize(
    ("kind", "sent"), [("api_key", ("x-api-key", TOKEN)), ("bearer", ("authorization", f"Bearer {TOKEN}"))]
)
def test_the_token_goes_to_the_model_and_nowhere_else(upstream: Upstream, kind: str, sent: tuple[str, str]) -> None:
    door = Gateway(socket.create_server(("127.0.0.1", 0)), access(upstream, kind), KEY)
    status, text = ask(door)
    arguments = Path(f"/proc/{door._process.pid}/cmdline")
    environment = Path(f"/proc/{door._process.pid}/environ")
    readable = [path.read_bytes() for path in (arguments, environment) if path.exists()]
    door.close()
    assert status == 200
    assert TOKEN not in text
    assert "[hidden]" in text
    assert "data: end" in text
    assert upstream.seen[0][sent[0]] == sent[1]
    assert upstream.seen[0]["path"] == "/base/v1/messages?beta=true"
    assert KEY not in "".join(value for name, value in upstream.seen[0].items() if name != "path")
    assert door.requests == [{"path": "/v1/messages", "model": "m1", "status": 200}]
    assert all(TOKEN.encode() not in content for content in readable)


def test_only_the_session_reaches_the_model_and_only_its_calls(upstream: Upstream) -> None:
    door = Gateway(socket.create_server(("127.0.0.1", 0)), access(upstream), KEY)
    try:
        assert ask(door, key="other")[0] == 401
        assert ask(door, path="/v1/files")[0] == 404
        assert door.refused() is None
        upstream.status = 429
        assert ask(door, model="a b")[0] == 429
    finally:
        door.close()
    assert len(upstream.seen) == 1
    assert door.requests == [{"path": "/v1/messages", "model": None, "status": 429}]
    assert door.refused() == 429


def test_a_model_that_does_not_answer() -> None:
    door = Gateway(socket.create_server(("127.0.0.1", 0)), Access("http://127.0.0.1:9", TOKEN, "api_key"), KEY)
    try:
        assert ask(door)[0] == 502
    finally:
        door.close()
    assert door.refused() == 502


def test_an_answer_that_breaks_off_is_no_answer(upstream: Upstream) -> None:
    door = Gateway(socket.create_server(("127.0.0.1", 0)), access(upstream), KEY)
    try:
        for events, refused in (
            ([b"message_start", b"message_stop"], None),
            ([b"message_start", b"error"], 502),
            ([b"message_start"], 502),
        ):
            upstream.events = events
            assert ask(door)[0] == 200
            wait_for(door, refused)
            assert door.refused() == refused
            assert not door.refused_the_session()
    finally:
        door.close()


def wait_for(door: Gateway, refused: int | None) -> None:
    """The report of a request reaches the runner through a pipe, a moment after its answer."""
    until = time.monotonic() + 5
    while door.refused() != refused and time.monotonic() < until:
        time.sleep(0.01)


def test_a_refused_request_is_the_sessions_only_after_an_answer(upstream: Upstream) -> None:
    door = Gateway(socket.create_server(("127.0.0.1", 0)), access(upstream), KEY)
    try:
        upstream.status = 400
        assert ask(door)[0] == 400
        wait_for(door, 400)
        assert not door.refused_the_session(), "the model never answered"
        upstream.status = 200
        assert ask(door)[0] == 200
        wait_for(door, None)
        for status, said, own in (
            (400, b"prompt is too long", True),
            (413, b"too large", True),
            (400, b"Your credit balance is too low", False),
            (529, b"overloaded", False),
        ):
            upstream.status, upstream.said = status, said
            before = len(door.requests)
            assert ask(door) == (status, said.decode())
            while len(door.requests) == before:
                time.sleep(0.01)
            assert door.refused_the_session() is own
    finally:
        door.close()


def token_file(directory: Path, content: str = TOKEN, mode: int = 0o600) -> str:
    file = directory / f"token-{mode:o}"
    file.write_text(content, encoding="utf-8")
    file.chmod(mode)
    return str(file)


def test_the_token_comes_only_from_a_file_of_its_user(tmp_path: Path) -> None:
    given = {URL_ENV: "https://model.example", KIND_ENV: "bearer"}
    for changes, why in (
        ({TOKEN_ENV: TOKEN}, "is set: hand the token over in a file"),
        ({TOKEN_ENV: TOKEN, TOKEN_FILE_ENV: token_file(tmp_path)}, "is set: hand the token over in a file"),
        ({TOKEN_FILE_ENV: token_file(tmp_path, mode=0o644)}, "readable for others"),
        ({TOKEN_FILE_ENV: str(tmp_path / "none")}, "cannot be read"),
        ({TOKEN_FILE_ENV: "/dev/null"}, "readable for others"),
        ({TOKEN_FILE_ENV: token_file(tmp_path, "\n", 0o400)}, "is empty"),
    ):
        with pytest.raises(gateway.AccessMissing, match=why) as refused:
            gateway.access_from(given | changes)
        assert TOKEN not in str(refused.value)


def test_every_missing_variable_is_named_and_no_value(tmp_path: Path) -> None:
    with pytest.raises(gateway.AccessMissing) as missing:
        gateway.access_from({})
    assert all(name in str(missing.value) for name in (URL_ENV, TOKEN_FILE_ENV, KIND_ENV))
    wrong = {URL_ENV: "ftp://model", TOKEN_FILE_ENV: token_file(tmp_path, f"{TOKEN} x"), KIND_ENV: "cookie"}
    with pytest.raises(gateway.AccessMissing) as refused:
        gateway.access_from(wrong)
    assert "is no http(s) address" in str(refused.value)
    assert "is none of api_key, bearer" in str(refused.value)
    assert "more than one word" in str(refused.value)
    assert TOKEN not in str(refused.value)


def test_the_access_never_shows_its_token(tmp_path: Path) -> None:
    file = token_file(tmp_path, TOKEN + "\n")
    found = gateway.access_from({URL_ENV: "https://model.example/", TOKEN_FILE_ENV: file, KIND_ENV: "bearer"})
    assert found == Access("https://model.example", TOKEN, "bearer")
    assert TOKEN not in repr(found)
