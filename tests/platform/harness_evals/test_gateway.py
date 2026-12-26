"""The model gateway: the token stays in its one process (`harness_evals.gateway`)."""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from harness_evals import gateway
from harness_evals.gateway import KIND_ENV, TOKEN_ENV, URL_ENV, Access, Gateway

TOKEN = "the-secret-token"
KEY = "dummy"


class Upstream(ThreadingHTTPServer):
    """A model API that repeats every credential it got in its answer."""

    daemon_threads = True
    status = 200
    seen: list[dict[str, str]]


class Echo(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        """Nothing is logged."""

    def do_POST(self) -> None:
        assert isinstance(self.server, Upstream)
        self.rfile.read(int(self.headers["content-length"]))
        given = {name.lower(): value for name, value in self.headers.items()}
        self.server.seen.append(given | {"path": self.path})
        data = f"data: {given.get('x-api-key')} {given.get('authorization')}\n\ndata: end\n".encode()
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


def test_every_missing_variable_is_named_and_no_value() -> None:
    with pytest.raises(gateway.AccessMissing) as missing:
        gateway.access_from({})
    assert all(name in str(missing.value) for name in (URL_ENV, TOKEN_ENV, KIND_ENV))
    wrong = {URL_ENV: "ftp://model", TOKEN_ENV: f"{TOKEN} x", KIND_ENV: "cookie"}
    with pytest.raises(gateway.AccessMissing) as refused:
        gateway.access_from(wrong)
    assert "is no http(s) address" in str(refused.value)
    assert "is none of api_key, bearer" in str(refused.value)
    assert "white space" in str(refused.value)
    assert TOKEN not in str(refused.value)


def test_the_access_never_shows_its_token() -> None:
    found = gateway.access_from({URL_ENV: "https://model.example/", TOKEN_ENV: TOKEN, KIND_ENV: "bearer"})
    assert found == Access("https://model.example", TOKEN, "bearer")
    assert TOKEN not in repr(found)
