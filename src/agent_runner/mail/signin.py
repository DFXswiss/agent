"""The parts of a mailbox's sign-in at its provider that need no network and no listener (ADR-904 stage S2c, ADR-4749
section 4): the OAuth 2.0 authorization-code flow with PKCE (RFC 7636, `S256`) through a loopback redirect (RFC 8252
section 7.3), as plain functions of the standard library.

Two callers share them, so the flow is written once: the agent tool's sign-in in one process
(`agent_platform.mailsignin`, which listens on the loopback itself) and the device request `mailbox.signin`
(`agent_runner.mail.requests`), whose two phases are two calls of the tool.

- `pkce()`: a code verifier and its `S256` challenge; `new_state()`: the random `state` of one attempt.
- `authorize_address(...)`: the provider's authorization address with the client, the redirect, the scope, the state,
  the challenge and the provider's extra parameters.
- `returned_code(address, redirect, state)`: the code of the address the provider redirected the browser to. The
  address must be the redirect itself (scheme, host, port; the root path) - anything else is `callback`; without a
  `code` the provider did not grant the sign-in (`denied`); a `state` that differs, compared in constant time as UTF-8
  bytes, is `state`.
- `exchange_form(...)`: the form of the token request (`grant_type=authorization_code` with the code verifier and the
  client secret when there is one).
- `refresh_token(status, answer)`: the refresh token of the token endpoint's answer - `token_refused` for a refusal or
  an answer out of form, `no_refresh_token` for one without a refresh token of printable ASCII.

`SignInFailed.reason` is one of `REASONS` and never carries a value of the sign-in: no code, state, verifier, secret,
token or address is put into an exception, a text or a log line here.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit

LOOPBACK = "127.0.0.1"
LOCALHOST = "localhost"
REDIRECT_HOSTS = (LOOPBACK, LOCALHOST)
"""The hosts of a loopback redirect: the address (any provider) and the name (a provider that ignores the port only of
`localhost`)."""
MAX_ADDRESS = 8192
"""The longest redirected address read (a provider's code and state are far shorter)."""
REASONS = frozenset({"callback", "denied", "state", "token_refused", "no_refresh_token", "unreachable", "address"})
"""`address`: the token endpoint is no public https address (the device request alone names it)."""


class SignInFailed(Exception):
    """A sign-in that did not finish; `reason` is one of `REASONS`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def pkce() -> tuple[str, str]:
    """A code verifier (43 to 128 characters of the unreserved set) and its `S256` challenge."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def new_state() -> str:
    """The random `state` of one attempt."""
    return secrets.token_urlsafe(24)


def redirect_address(host: str, port: int) -> str:
    """The loopback redirect of an attempt: the host the provider matches without a port, and the port."""
    return f"http://{host}:{port}"


def authorize_address(
    authorize_url: str,
    client_id: str,
    scope: str,
    redirect: str,
    *,
    state: str,
    challenge: str,
    extra: Mapping[str, str],
) -> str:
    """The provider's authorization address of an attempt (module docstring)."""
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **extra,
    }
    return f"{authorize_url}?{urlencode(query)}"


def granted_code(found: Mapping[str, str], state: str) -> str:
    """The code among the parameters the provider sent back: `denied` without one, `state` for another attempt's."""
    if "code" not in found:
        raise SignInFailed("denied")
    if not secrets.compare_digest(found.get("state", "").encode(), state.encode()):
        raise SignInFailed("state")
    return found["code"]


def returned_code(address: str, redirect: str, state: str) -> str:
    """The code of the address the provider redirected the browser to (module docstring)."""
    if not address or len(address) > MAX_ADDRESS or not address.isascii() or not address.isprintable():
        raise SignInFailed("callback")
    try:
        parts, wanted = urlsplit(address), urlsplit(redirect)
        same = (parts.scheme, parts.hostname, parts.port) == (wanted.scheme, wanted.hostname, wanted.port)
    except ValueError:
        raise SignInFailed("callback") from None
    if not same or parts.path not in ("", "/") or parts.username is not None:
        raise SignInFailed("callback")
    return granted_code(dict(parse_qsl(parts.query)), state)


def exchange_form(client_id: str, client_secret: str | None, code: str, redirect: str, verifier: str) -> dict[str, str]:
    """The form of the token request that exchanges the code (module docstring)."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    if client_secret is not None:
        form["client_secret"] = client_secret
    return form


def refresh_token(status: int, answer: object) -> str:
    """The refresh token of the token endpoint's answer (module docstring)."""
    if status != 200 or not isinstance(answer, dict):
        raise SignInFailed("token_refused")
    refresh = answer.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise SignInFailed("no_refresh_token")
    if not refresh.isascii() or not refresh.isprintable() or " " in refresh:
        raise SignInFailed("no_refresh_token")
    return refresh
