"""The provider double of a mailbox with the provider's own sign-in (ADR-904 stage S2c): OAuth 2.0 over HTTPS.

`ProviderDouble(mail)` serves, over HTTPS with the mail double's runtime CA (`DoubleServer` with `tls`):

- ``GET /authorize`` (the owner's browser): the authorization-code request with PKCE (`response_type=code`,
  `client_id`, `redirect_uri` on a loopback address, `state`, `code_challenge`, `code_challenge_method=S256`); the
  double signs in `user` at once and redirects to `redirect_uri` with `code` and `state` (``302``), or with
  `error=access_denied` when `deny` is set; an unknown client or a redirect that is no loopback address is ``400``
  (never redirected).
- ``POST /token`` (form): `grant_type=authorization_code` (`code`, `redirect_uri`, `client_id`, `code_verifier`
  checked against the challenge) and `grant_type=refresh_token` (`refresh_token`, `client_id`). A client with a secret
  needs `client_secret`. Each success issues an access token that signs in to `user` at the mail double with
  ``AUTHENTICATE XOAUTH2`` (`MailStore.grant_bearer`) and, at the code exchange and - with `rotate` - at each refresh, a
  new refresh token; a rotated refresh token is invalid at once (``invalid_grant``). With `offline_only` (Google's
  rule) the code exchange issues a refresh token only when the authorization asked `access_type=offline`.
  `_loopback` takes `localhost` as well (Microsoft's registered redirect).
- `fail_next(kind)` lets the next token request fail: `invalid_grant`, `invalid_client` (``400``/``401`` with that
  `error`), `server_error` (``500``), `malformed` (``200`` without an access token), `not_json` (``200`` with text),
  `huge` (``200`` above 64 KiB) or `slow` (no answer for `slow_seconds`). `revoke()` ends every refresh token.

`requests` keeps one line per token request: the grant type and the names of the form fields - never a value.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any, ClassVar, Self
from urllib.parse import parse_qsl, urlencode, urlsplit

from agent_doubles.common.server import BodyError, DoubleHandler, DoubleServer
from agent_doubles.mail.double import MailDouble

FAILURES = ("invalid_grant", "invalid_client", "server_error", "malformed", "not_json", "huge", "slow")
HUGE_BYTES = 64 * 1024 + 1


@dataclass
class _Code:
    challenge: str
    redirect_uri: str
    client_id: str
    offline: bool = False


@dataclass
class ProviderDouble:
    """A running provider double (module docstring)."""

    mail: MailDouble
    user: str
    client_id: str = "client-double"
    client_secret: str | None = None
    rotate: bool = True
    deny: bool = False
    offline_only: bool = False
    """Issue a refresh token at the code exchange only when the authorization asked `access_type=offline` (Google)."""
    slow_seconds: float = 2.0
    host: str = "127.0.0.1"
    requests: list[str] = field(default_factory=list)
    _codes: dict[str, _Code] = field(default_factory=dict)
    _refresh: set[str] = field(default_factory=set)
    _failures: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _server: DoubleServer | None = None

    def start(self) -> Self:
        assert self.mail.ca is not None, "the provider double serves HTTPS with the mail double's CA"
        handler = type("ProviderHandler", (_Handler,), {"double": self})
        self._server = DoubleServer(handler, self.host, 0, tls=self.mail.ca.server_context()).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.stop()
            self._server = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return self._server.url

    @property
    def token_url(self) -> str:
        return f"{self.url}/token"

    @property
    def authorize_url(self) -> str:
        return f"{self.url}/authorize"

    def fail_next(self, kind: str) -> None:
        assert kind in FAILURES, kind
        with self._lock:
            self._failures.append(kind)

    def issue_refresh(self) -> str:
        """A valid refresh token for `user` (as if the owner had signed in)."""
        token = "rt-" + secrets.token_urlsafe(24)
        with self._lock:
            self._refresh.add(token)
        return token

    def valid(self, refresh_token: str) -> bool:
        with self._lock:
            return refresh_token in self._refresh

    def revoke(self) -> None:
        with self._lock:
            self._refresh.clear()

    # --- the routes ---

    def authorize(self, query: dict[str, str]) -> tuple[int, dict[str, str]]:
        """``GET /authorize``: ``(302, {location})`` or ``(400, {error})``."""
        redirect = query.get("redirect_uri", "")
        if query.get("client_id") != self.client_id or not _loopback(redirect):
            return 400, {"error": "invalid_request"}
        state = query.get("state", "")
        if self.deny:
            return 302, {"location": f"{redirect}?{urlencode({'error': 'access_denied', 'state': state})}"}
        if query.get("response_type") != "code" or query.get("code_challenge_method") != "S256":
            return 400, {"error": "invalid_request"}
        code = "code-" + secrets.token_urlsafe(16)
        with self._lock:
            offline = query.get("access_type") == "offline"
            self._codes[code] = _Code(query.get("code_challenge", ""), redirect, self.client_id, offline)
        return 302, {"location": f"{redirect}?{urlencode({'code': code, 'state': state})}"}

    def token(self, form: dict[str, str]) -> tuple[int, Any]:
        """``POST /token``: the status and the JSON answer (or text, or bytes)."""
        grant = form.get("grant_type", "")
        self.requests.append(" ".join([grant, *sorted(form)]))
        with self._lock:
            failure = self._failures.pop(0) if self._failures else None
        if failure is not None:
            return _failure(failure, self.slow_seconds)
        if form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret:
            return 401, {"error": "invalid_client"}
        if grant == "authorization_code":
            return self._exchange(form)
        if grant == "refresh_token":
            return self._refreshed(form)
        return 400, {"error": "unsupported_grant_type"}

    def _exchange(self, form: dict[str, str]) -> tuple[int, Any]:
        with self._lock:
            code = self._codes.pop(form.get("code", ""), None)
        verifier = form.get("code_verifier", "")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        if code is None or code.redirect_uri != form.get("redirect_uri") or code.challenge != challenge:
            return 400, {"error": "invalid_grant"}
        offline = code.offline or not self.offline_only
        return 200, self._issue(self.issue_refresh() if offline else None)

    def _refreshed(self, form: dict[str, str]) -> tuple[int, Any]:
        old = form.get("refresh_token", "")
        with self._lock:
            if old not in self._refresh:
                return 400, {"error": "invalid_grant", "error_description": "the refresh token is not valid"}
            if self.rotate:
                self._refresh.discard(old)
        answer = self._issue(self.issue_refresh() if self.rotate else None)
        return 200, answer

    def _issue(self, refresh_token: str | None) -> dict[str, Any]:
        access = "at-" + secrets.token_urlsafe(24)
        self.mail.store.grant_bearer(self.user, access)
        answer: dict[str, Any] = {"access_token": access, "token_type": "Bearer", "expires_in": 3600}
        if refresh_token is not None:
            answer["refresh_token"] = refresh_token
        return answer


def _loopback(uri: str) -> bool:
    try:
        parts = urlsplit(uri)
        host = parts.hostname or ""
        return parts.scheme == "http" and (host == "localhost" or ip_address(host).is_loopback)
    except ValueError:
        return False


ANSWERS: dict[str, tuple[int, Any]] = {
    "invalid_grant": (400, {"error": "invalid_grant"}),
    "invalid_client": (401, {"error": "invalid_client"}),
    "server_error": (500, {"error": "server_error"}),
    "malformed": (200, {"token_type": "Bearer"}),
    "not_json": (200, "<html>sign in</html>"),
    "huge": (200, b"x" * HUGE_BYTES),
}
"""The answers of `fail_next` (`slow` waits, then answers like `server_error`)."""


def _failure(kind: str, slow_seconds: float) -> tuple[int, Any]:
    if kind == "slow":
        time.sleep(slow_seconds)
        return 503, {"error": "temporarily_unavailable"}
    return ANSWERS[kind]


class _Handler(DoubleHandler):
    server_version = "provider-double/1"
    double: ClassVar[ProviderDouble]

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        if parts.path != "/authorize":
            self.send_json(404, {"error": "not_found"})
            return
        status, answer = self.double.authorize(dict(parse_qsl(parts.query)))
        if status == 302:
            self.send_body(302, b"", "text/plain", [("location", answer["location"])])
            return
        self.send_json(status, answer)

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/token":
            self.send_json(404, {"error": "not_found"})
            return
        try:
            raw = self.read_body()
        except BodyError as exc:
            self.send_json(exc.status, {"error": exc.message})
            return
        status, answer = self.double.token(dict(parse_qsl(raw.decode("utf-8", "replace"))))
        if isinstance(answer, bytes):
            self.send_body(status, answer, "application/json")
        elif isinstance(answer, str):
            self.send_body(status, answer.encode(), "text/html")
        else:
            self.send_json(status, answer)
