"""The token of the GitHub App: the key from its socket, the restricted token of a fake API, and a fetch over HTTP that
a local server allows only with that token."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from agent_gitmirror.apptoken import KEY_BYTES, KEY_NAME, AppTokenError, AppTokens, read_key
from agent_gitmirror.git import Git
from agent_gitmirror.metrics import Metrics
from agent_gitmirror.settings import App
from agent_gitmirror.store import Store
from tests.platform.gitmirror.kit import REPO, Upstream, git, settings

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TOKEN = "ghs-token"
HOUR = 3600.0


def pem(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> bytes:
    encoding, form = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8
    return key.private_bytes(encoding, form, serialization.NoEncryption())


def line(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey = KEY, name: str = KEY_NAME) -> bytes:
    return f"{name}=".encode() + base64.b64encode(pem(key)) + b"\n"


@contextlib.contextmanager
def delivering(path: Path, answer: bytes, wait: float = 0) -> Iterator[list[int]]:
    """A secrets socket at `path` that gives every connection `answer`; one entry per delivery."""
    count: list[int] = []
    ended = threading.Event()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen()
    listener.settimeout(0.05)

    def serve() -> None:
        while not ended.is_set():
            with contextlib.suppress(OSError):
                connection, _ = listener.accept()
                with connection:
                    count.append(1)
                    ended.wait(wait)
                    connection.sendall(answer)

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        yield count
    finally:
        ended.set()
        thread.join()
        listener.close()


class GitHub(ThreadingHTTPServer):
    """The two parts of GitHub the mirror talks to: the API that mints a token, and Git over smart HTTP."""

    def __init__(self, root: Path) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.root = root
        self.minted: list[tuple[str, str, Any]] = []
        self.expires = time.time() + HOUR
        self.answer: Callable[[], tuple[int, Any]] = self.mint
        self.url = f"http://127.0.0.1:{self.server_port}"

    def mint(self) -> tuple[int, Any]:
        moment = datetime.fromtimestamp(self.expires, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return 201, {"token": f"{TOKEN}{len(self.minted)}", "expires_at": moment}


class Handler(BaseHTTPRequestHandler):
    server: GitHub

    def log_message(self, *_args: Any) -> None:
        """Quiet."""

    def do_GET(self) -> None:
        self._git()

    def do_POST(self) -> None:
        if not self.path.startswith("/app/"):
            self._git()
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.minted.append((self.path, self.headers["Authorization"], body))
        status, answer = self.server.answer()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", f"{self.server.url}/elsewhere")
        self.end_headers()
        self.wfile.write(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def _git(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        expected = base64.b64encode(f"x-access-token:{TOKEN}1".encode()).decode()
        if self.headers.get("Authorization") != f"Basic {expected}":
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Git"')
            self.end_headers()
            return
        path, _, query = self.path.partition("?")
        env = {
            "PATH": os.environ["PATH"],
            "GIT_PROJECT_ROOT": str(self.server.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
            "CONTENT_LENGTH": str(len(body)),
        }
        done = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True, check=True)
        head, _, rest = done.stdout.partition(b"\r\n\r\n")
        self.send_response(200)
        for item in head.decode().splitlines():
            name, _, value = item.partition(": ")
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(rest)


@pytest.fixture
def github(upstream: Upstream) -> Iterator[GitHub]:
    with GitHub(upstream.root) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def key_socket(tmp_path: Path) -> Iterator[tuple[Path, list[int]]]:
    path = tmp_path / "key.sock"
    with delivering(path, line()) as count:
        yield path, count


def tokens(github: GitHub, path: Path, clock: Callable[[], float] = time.time) -> AppTokens:
    return AppTokens(App(12, 34, path, github.url), ["Acme/Widgets", "acme/base"], clock=clock)


def test_a_restricted_token_is_kept_until_shortly_before_its_end(
    github: GitHub, key_socket: tuple[Path, list[int]]
) -> None:
    path, deliveries = key_socket
    now = [time.time()]
    made = tokens(github, path, lambda: now[0])
    github.expires = now[0] + HOUR
    assert made.token(REPO, timeout=30) == f"{TOKEN}1"
    assert made.token(REPO, timeout=30) == f"{TOKEN}1"
    ((target, authorization, body),) = github.minted
    assert target == "/app/installations/34/access_tokens"
    assert body == {"permissions": {"contents": "read"}, "repositories": ["Widgets"]}  # as configured, this one alone
    signed, _, signature = authorization.removeprefix("Bearer ").rpartition(".")
    raw = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
    KEY.public_key().verify(raw, signed.encode(), padding.PKCS1v15(), hashes.SHA256())
    head, claims = (json.loads(base64.urlsafe_b64decode(part + "==")) for part in signed.split("."))
    assert head == {"alg": "RS256", "typ": "JWT"}
    assert claims == {"iss": "12", "iat": int(now[0]) - 60, "exp": int(now[0]) + 540}
    now[0] += HOUR - 299  # less than five minutes before its end
    github.expires = now[0] + HOUR
    assert made.token(REPO, timeout=30) == f"{TOKEN}2"
    assert made.token("acme/base", timeout=30) == f"{TOKEN}3"
    assert github.minted[-1][2]["repositories"] == ["base"]
    assert deliveries == [1]  # the key is read once


@pytest.mark.parametrize(
    ("status", "answer", "code"),
    [
        (422, {}, "mint_refused 422"),
        (302, {}, "mint_refused 302"),
        (201, b"{", "mint_failed"),
        (201, [], "mint_failed"),
        (201, {"token": TOKEN}, "mint_failed"),
        (201, {"token": "a b", "expires_at": "2027-01-10T00:00:00Z"}, "mint_failed"),
        (201, {"token": TOKEN, "expires_at": "2027-01-10T00:00:00"}, "mint_failed"),
    ],
)
def test_no_token(github: GitHub, key_socket: tuple[Path, list[int]], status: int, answer: Any, code: str) -> None:
    github.answer = lambda: (status, answer)
    with pytest.raises(AppTokenError) as failed:
        tokens(github, key_socket[0]).token(REPO, timeout=30)
    assert str(failed.value) == code


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        line()[:-1],
        line() + line(),
        line(name="AGENT_OTHER_KEY"),
        f"{KEY_NAME}=!!\n".encode(),
        f"{KEY_NAME}={base64.b64encode(b'no key').decode()}\n".encode(),
        line(ec.generate_private_key(ec.SECP256R1())),
        b"x" * (KEY_BYTES + 1),
    ],
)
def test_a_delivery_that_is_no_key(tmp_path: Path, answer: bytes) -> None:
    with delivering(tmp_path / "s", answer), pytest.raises(AppTokenError, match=r"^key_invalid$"):
        read_key(tmp_path / "s", timeout=30)


def test_no_delivery_in_time(github: GitHub, tmp_path: Path) -> None:
    with pytest.raises(AppTokenError, match=r"^key_unavailable$"):
        read_key(tmp_path / "absent", timeout=1)
    with delivering(tmp_path / "s", line(), wait=5), pytest.raises(AppTokenError, match=r"^key_unavailable$"):
        read_key(tmp_path / "s", timeout=0.1)
    made = tokens(github, tmp_path / "absent")
    for lock in (made._locks[REPO], made._key_lock):
        with lock, pytest.raises(AppTokenError, match=r"^busy$"):
            made.token(REPO, timeout=0)


def test_a_repository_github_gives_no_token_for_leaves_the_others_alone(
    github: GitHub,
    key_socket: tuple[Path, list[int]],
    upstream: Upstream,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GitHub answers 422 to a token that names a repository the installation does not reach: that one stays not ready,
    with the reason in the log; the other one of the same owner is fetched."""
    first = upstream.create()
    app = {"GITHUB_APP_ID": "12", "GITHUB_APP_INSTALLATION_ID": "34", "GITHUB_APP_KEY_SOCKET": str(key_socket[0])}
    named = {"REPOS": "Acme/Unreached,Acme/Widgets", "GITHUB_API": github.url}
    chosen = settings(tmp_path / "root", github.url, **named, **app)
    assert chosen.app is not None

    def answer() -> tuple[int, Any]:
        if github.minted[-1][2]["repositories"] == ["Unreached"]:
            return 422, {}
        moment = datetime.fromtimestamp(github.expires, UTC).isoformat()
        return 201, {"token": f"{TOKEN}1", "expires_at": moment}

    github.answer = answer
    calls = Git(chosen.root / ".run", chosen.transport)
    made = Store(chosen, calls, Metrics(), AppTokens(chosen.app, chosen.configured))
    assert [made.sync(repo, "start") for repo in chosen.repos] == [False, True]
    assert [made.ready(repo) for repo in chosen.repos] == [False, True]
    assert made.ensure(REPO, [first]) == "hit"
    assert "sync repo=acme/unreached trigger=start failed: AppTokenError: mint_refused 422" in caplog.text
    assert [body["repositories"] for _path, _signed, body in github.minted] == [["Unreached"], ["Widgets"]]


def test_git_fetches_with_the_token(
    github: GitHub,
    key_socket: tuple[Path, list[int]],
    upstream: Upstream,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The real `git` over HTTP: with the token both the full fetch and a missing commit come; without one, or with a
    refused one, nothing does. The token is in no file of the data directory and in no log line."""
    caplog.set_level("INFO", "agent_gitmirror")
    first = upstream.create()
    root = tmp_path / "root"
    app = {"GITHUB_APP_ID": "12", "GITHUB_APP_INSTALLATION_ID": "34", "GITHUB_APP_KEY_SOCKET": str(key_socket[0])}
    chosen = settings(root, github.url, GITHUB_API=github.url, **app)
    assert chosen.app is not None
    calls = Git(root / ".run", chosen.transport)
    assert not Store(chosen, calls, Metrics()).sync(REPO, "start")
    made = Store(chosen, calls, Metrics(), AppTokens(chosen.app, chosen.configured))
    assert made.sync(REPO, "start")
    late = upstream.commit({"a": "b"}, first)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=upstream.path())
    assert made.ensure(REPO, [late]) == "fetched"
    for file in root.rglob("*"):
        assert not file.is_file() or TOKEN.encode() not in file.read_bytes()
    github.answer = lambda: (403, {})
    refused = Store(chosen, calls, Metrics(), AppTokens(chosen.app, chosen.configured))
    assert refused.ensure(REPO, ["1" * 40]) == "miss"
    assert not refused.sync(REPO, "reconcile")
    assert "failed: AppTokenError: mint_refused 403" in caplog.text
    assert TOKEN not in caplog.text
