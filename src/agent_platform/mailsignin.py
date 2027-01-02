"""The owner's one-time sign-in of a mailbox at its provider (ADR-904 stage S2c; 11-agent-access.md section 8.4).

A mailbox whose provider allows only its own sign-in (no IMAP password) is signed in once by its owner, in the owner's
browser, with a client the owner registered at the provider: `agent-platform mailbox signin`. The platform has no
client of its own at any provider and keeps no client secret; the owner's client ID (and secret, where the provider
requires one for a desktop client) come with the command and are sealed into the mailbox record with the refresh token.

`authorize(...)` runs the OAuth 2.0 authorization-code flow with PKCE (RFC 7636, `S256`) through a loopback redirect
(RFC 8252 section 7.3):

1. a listener on the loopback with a free port - the pairing's (`pairing.serve_loopback`), which gives every accepted
   connection at most the time left, so a connection that sends nothing never holds the wait past its end; the
   redirect address is `http://<host>:<port>` with the host the provider matches without a port (`Provider.
   redirect_host`): `http://localhost:<port>` for Microsoft (Entra ignores the port only of `localhost`; the owner
   registers `http://localhost`, and the listener answers on `127.0.0.1` and `::1`, as a browser may resolve either),
   `http://127.0.0.1:<port>` for Google and any other provider (the owner registers a desktop client, or the loopback
   address); the path is the root, as registered;
2. the provider's authorization address with `response_type=code`, the client ID, the redirect, the scope, a random
   `state`, the code challenge and the provider's extra parameters is opened in the browser (`pairing.open_browser`,
   `AGENT_PLATFORM_BROWSER`) and printed to stderr for a browser on another computer (forward the port, `ssh -L`);
3. the first request to the callback ends the wait: an `error` (the owner declined) is `sign_in_failed` `denied`, a
   `state` that differs (compared as UTF-8 bytes, so any text the browser sends is a refusal, never an internal
   failure) is `sign_in_failed` `state`, no callback within `SIGN_IN_TIMEOUT_S` is `sign_in_failed`
   `timeout`; the page tells the owner to return to the terminal;
4. the code is exchanged at the token address (`grant_type=authorization_code` with the code verifier and the client
   secret when there is one, within `TOKEN_TIMEOUT_S`): an answer without a refresh token is `sign_in_failed`
   `no_refresh_token` (the provider needs the scope for offline access, `PROVIDERS`), a refusal `token_refused`, no
   answer `unreachable`.

The refresh token is returned to the caller only; the access token of the exchange is dropped (the central executor
gets its own at every use). Nothing of the exchange is printed or logged. `PROVIDERS` holds the public endpoints of
two providers from their documentation (`--provider`; its name is stored with the mailbox, so `--id` alone signs in
again with the same parameters and redirect); any other provider takes `--authorize-url`, `--token-url` and `--scope`
instead.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx

from agent_platform.errors import PlatformError
from agent_platform.pairing import open_browser, serve_loopback
from agent_runner.mail import signin

SIGN_IN_TIMEOUT_S = 300.0
TOKEN_TIMEOUT_S = 30.0
CALLBACK = "/"
LOOPBACK = signin.LOOPBACK
LOCALHOST = signin.LOCALHOST
DONE_PAGE = b"<!doctype html><title>Signed in</title><p>The sign-in is done. Return to the terminal.</p>"
FAILED_PAGE = b"<!doctype html><title>Not signed in</title><p>The sign-in did not finish. Return to the terminal.</p>"

Browse = Callable[[Mapping[str, str], str, str], None]


@dataclass(frozen=True)
class Provider:
    """The public endpoints, IMAP host and scope of a provider (from its documentation), the parameters its
    authorization needs for a refresh token, and the host of the loopback redirect it matches without a port."""

    authorize_url: str
    token_url: str
    imap_host: str
    scope: str
    extra: Mapping[str, str] = field(default_factory=dict)
    redirect_host: str = LOOPBACK


PROVIDERS: dict[str, Provider] = {
    # Microsoft Entra ignores the port only of a `localhost` redirect: register `http://localhost`
    "microsoft": Provider(
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "outlook.office365.com",
        "https://outlook.office.com/IMAP.AccessAsUser.All offline_access",
        redirect_host=LOCALHOST,
    ),
    # a Google desktop client takes the loopback address with any port
    "google": Provider(
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        "imap.gmail.com",
        "https://mail.google.com/",
        {"access_type": "offline", "prompt": "consent"},
    ),
}


@dataclass(frozen=True)
class Client:
    """The owner's client at the provider and where to sign in (`extra` and `redirect_host` of its `Provider`)."""

    authorize_url: str
    token_url: str
    client_id: str
    scope: str
    client_secret: str | None = field(default=None, repr=False)
    extra: Mapping[str, str] = field(default_factory=dict)
    redirect_host: str = LOOPBACK


pkce = signin.pkce
"""A code verifier and its `S256` challenge: the shared flow's (`agent_runner.mail.signin`), which the device request
`mailbox.signin` runs as well."""


def _handler(found: dict[str, str], done: Callable[[], None]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            """Nothing of the callback is logged (it carries the code)."""

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            if parts.path != CALLBACK:
                self.send_response(404)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            found.update(parse_qsl(parts.query))
            page = DONE_PAGE if "code" in found else FAILED_PAGE
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            if found:
                done()

    return Handler


def _callback(client: Client, environ: Mapping[str, str], browse: Browse, timeout: float) -> tuple[str, str, str]:
    """Steps 1 to 3 of the module docstring: `(code, redirect_uri, verifier)`. The listener is the pairing's
    (`pairing.serve_loopback`), which bounds every connection by the time left."""
    found: dict[str, str] = {}
    verifier, challenge = pkce()
    state = signin.new_state()
    redirects: list[str] = []

    def ready(port: int) -> None:
        redirect = signin.redirect_address(client.redirect_host, port)
        redirects.append(redirect)
        url = signin.authorize_address(
            client.authorize_url,
            client.client_id,
            client.scope,
            redirect,
            state=state,
            challenge=challenge,
            extra=client.extra,
        )
        print(f"agent-platform: sign in to the mailbox in the browser ({int(timeout)} s): {url}", file=sys.stderr)
        browse(environ, url, f"agent-platform: open {url}")

    expired = PlatformError("sign_in_failed", reason="timeout")
    both = client.redirect_host == LOCALHOST  # a browser may resolve `localhost` to `::1`
    serve_loopback(lambda _port, done: _handler(found, done), ready, timeout, expired, ipv6=both)
    redirect = redirects[0]
    try:
        return signin.granted_code(found, state), redirect, verifier
    except signin.SignInFailed as failed:
        raise PlatformError("sign_in_failed", reason=failed.reason) from None


def _exchange(client: Client, code: str, redirect: str, verifier: str) -> str:
    """Step 4 of the module docstring: the refresh token."""
    form = signin.exchange_form(client.client_id, client.client_secret, code, redirect, verifier)
    try:
        response = httpx.post(
            client.token_url,
            data=form,
            headers={"Accept": "application/json"},
            timeout=TOKEN_TIMEOUT_S,
            follow_redirects=False,
        )
    except httpx.HTTPError:
        raise PlatformError("sign_in_failed", reason="unreachable") from None
    try:
        answer = response.json()
    except ValueError:
        answer = None
    try:
        return signin.refresh_token(response.status_code, answer)
    except signin.SignInFailed as failed:
        raise PlatformError("sign_in_failed", reason=failed.reason) from None


def authorize(client: Client, environ: Mapping[str, str], *, timeout: float | None = None) -> str:
    """The owner's sign-in (module docstring); the refresh token. The token request verifies TLS with the system's trust
    store (`SSL_CERT_FILE` honoured)."""
    wait = SIGN_IN_TIMEOUT_S if timeout is None else timeout
    code, redirect, verifier = _callback(client, environ, open_browser, wait)
    return _exchange(client, code, redirect, verifier)
