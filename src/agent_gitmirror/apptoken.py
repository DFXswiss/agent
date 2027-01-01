"""The installation tokens of a GitHub App for the fetches of the Git mirror, in memory only.

The App's private key comes from a Unix socket, with the contract of the hub's own reader of such a socket
(`agent_hub.dfx_app.socket_key`): the service behind it writes one line `<KEY_NAME>=<base64 of the PEM>`, ends it with
a line feed and closes the connection. The key is read when the first token is needed and stays in the memory of the
process.

A token is minted per covered repository, restricted to reading the contents of exactly this one, and renewed
`EARLY_SECONDS` before it expires. The request names the repository in the spelling of the configuration; everything
else here compares lower case. GitHub refuses a token (`mint_refused 422`) that names a repository the installation does
not reach; with a token of its own per repository that leaves this one repository without its fetch and no other.
Neither the key nor a token is ever written to a file, a log, a command line or an error; `AppTokenError` names a code
only. Without a token the fetch fails: there is no fallback.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agent_gitmirror.settings import App

KEY_NAME = "AGENT_GITMIRROR_GITHUB_APP_KEY"
KEY_SECONDS = 180.0
"""The bound of one delivery of the key, as at the hub: a person may have to touch a security key for it."""
KEY_BYTES = 64 * 1024
KEY_BITS = 2048
API_SECONDS = 15.0
ANSWER_BYTES = 1024 * 1024
EARLY_SECONDS = 300.0
LINE_RE = re.compile(rb"([A-Z_][A-Z0-9_]*)=([^\r\n\x00]+)\n")
TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{1,1024}")


class AppTokenError(Exception):
    """No token: `key_unavailable`, `key_invalid`, `mint_refused` (with the status), `mint_failed` or `busy`."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a refusal: the App's signed token goes to the configured address only."""

    def redirect_request(self, *_args: Any) -> None:
        return None


def read_key(path: Path, *, timeout: float) -> rsa.RSAPrivateKey:
    """The App's private key from the socket at `path` (module docstring), within `timeout` seconds in all."""
    deadline = time.monotonic() + timeout
    answer = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(max(timeout, 0.001))
            connection.connect(str(path))
            while chunk := connection.recv(65536):
                answer += chunk
                if len(answer) > KEY_BYTES:
                    raise AppTokenError("key_invalid")
                connection.settimeout(max(deadline - time.monotonic(), 0.001))
    except OSError:
        raise AppTokenError("key_unavailable") from None
    match = LINE_RE.fullmatch(answer)
    if match is None or match.group(1) != KEY_NAME.encode("ascii"):
        raise AppTokenError("key_invalid")
    try:
        key = serialization.load_pem_private_key(base64.b64decode(match.group(2), validate=True), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AppTokenError("key_invalid") from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < KEY_BITS:
        raise AppTokenError("key_invalid")
    return key


class AppTokens:
    """The tokens of `app` for the repositories `configured`, named as the configuration spells them (module
    docstring)."""

    def __init__(self, app: App, configured: Sequence[str], *, clock: Callable[[], float] = time.time) -> None:
        self.app = app
        self.clock = clock
        self._names = {repo.lower(): repo.partition("/")[2] for repo in configured}
        self._locks = {repo: threading.Lock() for repo in self._names}
        self._key_lock = threading.Lock()
        self._key: rsa.RSAPrivateKey | None = None
        self._tokens: dict[str, tuple[str, float]] = {}
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def token(self, repo: str, *, timeout: float) -> str:
        """A token for the covered repository `repo` (lower case), within `timeout` seconds, or `AppTokenError`."""
        deadline = time.monotonic() + timeout
        with _held(self._locks[repo], deadline):
            token, expires = self._tokens.get(repo, ("", 0.0))
            if self.clock() < expires - EARLY_SECONDS:
                return token
            with _held(self._key_lock, deadline):
                if self._key is None:
                    self._key = read_key(self.app.key_socket, timeout=min(deadline - time.monotonic(), KEY_SECONDS))
                key = self._key
            left = min(deadline - time.monotonic(), API_SECONDS)
            self._tokens[repo] = self._mint(key, self._names[repo], left)
            return self._tokens[repo][0]

    def _mint(self, key: rsa.RSAPrivateKey, name: str, timeout: float) -> tuple[str, float]:
        """A new token and when it expires."""
        request = urllib.request.Request(
            f"{self.app.api}/app/installations/{self.app.installation_id}/access_tokens",
            data=json.dumps({"permissions": {"contents": "read"}, "repositories": [name]}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._assertion(key)}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "agent-gitmirror",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=max(timeout, 0.001)) as response:
                answer = json.loads(response.read(ANSWER_BYTES))
            token, expires = answer["token"], datetime.fromisoformat(answer["expires_at"])
        except urllib.error.HTTPError as error:
            error.close()
            raise AppTokenError(f"mint_refused {error.code}") from None
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            raise AppTokenError("mint_failed") from None
        if not isinstance(token, str) or TOKEN_RE.fullmatch(token) is None or expires.tzinfo is None:
            raise AppTokenError("mint_failed")
        return token, expires.timestamp()

    def _assertion(self, key: rsa.RSAPrivateKey) -> str:
        """The App's own short-lived JWT (RS256): issued a minute ago against a clock difference, good for nine."""
        now = int(self.clock())
        claims = {"iat": now - 60, "exp": now + 540, "iss": str(self.app.app_id)}
        body = f"{_segment({'alg': 'RS256', 'typ': 'JWT'})}.{_segment(claims)}"
        return f"{body}.{_encoded(key.sign(body.encode('ascii'), padding.PKCS1v15(), hashes.SHA256()))}"


@contextlib.contextmanager
def _held(lock: threading.Lock, deadline: float) -> Iterator[None]:
    """Hold `lock`, waiting for it until `deadline` at most, or `AppTokenError`."""
    if not lock.acquire(timeout=max(deadline - time.monotonic(), 0)):
        raise AppTokenError("busy")
    try:
        yield
    finally:
        lock.release()


def _segment(value: Mapping[str, object]) -> str:
    return _encoded(json.dumps(value, separators=(",", ":")).encode("utf-8"))


def _encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
