"""Device request `mailbox.signin` (`<area>/requests.py:HANDLERS`; ADR-4749 section 4, ADR-904 stage S2c;
`contracts/requests/mailbox.signin.*`): the sign-in of a mailbox at its provider in two phases, each one call of the
agent tool (`agent-platform mailbox signin`), so the caller needs no process that stays and no listener.

**Who.** The hub admits a request of this kind and every follow-up to one only from the person's own identity or the
person's agent with active full access (`agent_hub.agents.fullaccess.require_active_full`). The device adds what it can
prove itself: an agent whose verified log entry names a session's access is answered `failed` `forbidden`
(`Flow.session_agent`), and a follow-up is served only from the sender of its root - one of another sender is left
unanswered (journal line `follow_ignored`), so nobody but the sender hands in the redirected address.

**Phase one** (the root, body `{client, mailbox}`): `client` is the owner's client at the provider - `authorize_url`
and `token_url` (https), `client_id`, `scope`, the `client_secret` where the provider requires one, the provider's
`extra` parameters and the `redirect_host` it matches without a port (`signin.REDIRECT_HOSTS`); `mailbox` is the
tool's own note of where the sign-in belongs, which the device only hands back. The device makes the `state` and the
PKCE verifier (`agent_runner.mail.signin`), keeps both in memory for the request's lifetime, picks the redirect
`http://<redirect_host>:<port>` with a random port of the dynamic range - nothing listens there: the browser of whoever
signs in ends on an address it cannot load, and that address is what phase two hands in - and answers
`{step: "authorize", url}` with the provider's address.

**Phase two** (a follow-up, body `{callback}`): the redirected address. The device asks the hub once more whether it
still serves both requests (`Flow.confirm`), checks that the address is the redirect and compares its `state` in
constant time (`signin.returned_code`), exchanges the code at the token endpoint (`oauth.token_request`: public
addresses only, no redirect, the device's trust store) and answers the follow-up, final, with
`{step: "done", refresh_token, client, mailbox}` - the tool seals the record, in another process than phase one, so the
client comes back with the token. One attempt has one address: any failure ends the sign-in.

**Failures** (`{step: "failed", code, reason}`, final): `forbidden` (above); `upstream_error` with `request` (a body
out of form) or `address` (the token endpoint is no public https address); `code_invalid` with `callback` (not the
redirect of this attempt), `denied` (the provider granted nothing) or `state` (another attempt's); `token_refused`;
`token_invalid` with `no_refresh_token`; `upstream_unreachable`; `timeout` when no address arrived in time.

What the provider's page asks of the account's owner is the provider's condition and stays (ADR-4749 section 6): the
device opens no page and answers no check. No code, state, verifier, secret, token or address is written to a log line,
an exception or an audit row: the journal lines below carry the request's ID and a fixed word.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.mail import oauth, signin
from agent_runner.operations.extensions import OperationFailed
from agent_runner.vaultuse import web

KIND = "mailbox.signin"
PORTS = (49152, 65535)
"""The dynamic ports (RFC 6335) a redirect's port is drawn from."""
MARGIN_S = 45.0
"""Seconds of the request's lifetime kept for the exchange and its answer (`oauth.TOKEN_TIMEOUT_S` and the sends)."""
MAX_ADDRESS = 2040
"""The longest authorization address answered (`contracts/requests/mailbox.signin.response.json`)."""
MAX_NOTE = 8192
"""The longest `mailbox` note handed back, as JSON text."""
TEXT_RE = re.compile(r"[!-~]{1,1024}")
CLIENT_RE = re.compile(r"[!-~]{1,512}")
"""A client ID and a client secret."""
SCOPE_RE = re.compile(r"[!-~]([ -~]{0,1022}[!-~])?")
ADDRESS_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[!-~]{0,1024})?")
PROVIDERS = frozenset({"microsoft", "google"})
EXTRA_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_EXTRA = 16
RESERVED = frozenset(
    {
        "response_type",
        "client_id",
        "redirect_uri",
        "scope",
        "state",
        "code_challenge",
        "code_challenge_method",
        "client_secret",
        "code",
        "code_verifier",
        "grant_type",
    }
)
"""The parameters of the flow itself, which no `extra` replaces."""
CLIENT_REQUIRED = frozenset({"authorize_url", "token_url", "client_id", "scope", "redirect_host"})
CLIENT_OPTIONAL = frozenset({"client_secret", "extra", "provider"})
CODES: Mapping[str, str] = {
    "request": "upstream_error",
    "address": "upstream_error",
    "callback": "code_invalid",
    "denied": "code_invalid",
    "state": "code_invalid",
    "token_refused": "token_refused",
    "no_refresh_token": "token_invalid",
    "unreachable": "upstream_unreachable",
}
"""The failure code of each reason (module docstring)."""


def _line(flow: Any, text: str) -> None:
    flow.context.log.write(f"runner.mailbox_signin {text} request_id={flow.id}\n")
    flow.context.log.flush()


def _text(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_client(client: object) -> bool:
    """Whether `client` is the owner's client of a root's body (module docstring)."""
    if not isinstance(client, dict) or not CLIENT_REQUIRED <= set(client) <= CLIENT_REQUIRED | CLIENT_OPTIONAL:
        return False
    extra = client.get("extra", {})
    return (
        _text(client["authorize_url"], ADDRESS_RE)
        and "?" not in client["authorize_url"]
        and "#" not in client["authorize_url"]
        and _text(client["token_url"], ADDRESS_RE)
        and web.target(client["token_url"]) is not None
        and _text(client["client_id"], CLIENT_RE)
        and _text(client["scope"], SCOPE_RE)
        and client["redirect_host"] in signin.REDIRECT_HOSTS
        and ("client_secret" not in client or _text(client["client_secret"], CLIENT_RE))
        and ("provider" not in client or client["provider"] in PROVIDERS)
        and isinstance(extra, dict)
        and len(extra) <= MAX_EXTRA
        and all(_text(name, EXTRA_RE) and name not in RESERVED for name in extra)
        and all(_text(value, TEXT_RE) for value in extra.values())
    )


def valid_note(note: object) -> bool:
    """Whether `note` is a `mailbox` note the device hands back: a JSON object of bounded size."""
    return isinstance(note, dict) and len(json.dumps(note)) <= MAX_NOTE


async def _fail(flow: Any, reason: str, *, to: Any = None, code: str | None = None) -> None:
    """The final `failed` of the sign-in with its fixed reason (never a value of the sign-in)."""
    _line(flow, f"failed reason={reason}")
    await flow.respond({"step": "failed", "code": code or CODES[reason], "reason": reason}, final=True, to=to)


async def _exchange(client: Mapping[str, Any], code: str, redirect: str, verifier: str) -> str:
    """The refresh token for the code (module docstring, phase two); `signin.SignInFailed` otherwise."""
    target = web.target(client["token_url"])
    if target is None:
        raise signin.SignInFailed("address")
    form = signin.exchange_form(client["client_id"], client.get("client_secret"), code, redirect, verifier)
    try:
        status, answer = await oauth.token_request(target, form)
    except OperationFailed as failed:
        raise signin.SignInFailed("address" if failed.code == "rights_denied" else "unreachable") from None
    finally:
        form.clear()
    try:
        return signin.refresh_token(status, answer)
    finally:
        answer.clear()


async def mailbox_signin(flow: Any) -> None:
    """The handler of `mailbox.signin` (module docstring)."""
    if flow.session_agent:
        _line(flow, "refused reason=session_agent")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    body = flow.body
    client, note = body.get("client"), body.get("mailbox")
    if set(body) != {"client", "mailbox"} or not valid_client(client) or not valid_note(note):
        await _fail(flow, "request")
        return
    verifier, challenge = signin.pkce()
    state = signin.new_state()
    port = PORTS[0] + secrets.randbelow(PORTS[1] - PORTS[0] + 1)
    redirect = signin.redirect_address(client["redirect_host"], port)
    extra = client.get("extra", {})
    address = signin.authorize_address(
        client["authorize_url"],
        client["client_id"],
        client["scope"],
        redirect,
        state=state,
        challenge=challenge,
        extra=extra,
    )
    if len(address) > MAX_ADDRESS:
        await _fail(flow, "request")
        return
    await flow.respond({"step": "authorize", "url": address})
    _line(flow, "authorize")
    while True:
        follow = await flow.wait_follow_up(flow.remaining() - MARGIN_S)
        if follow is None:
            await _fail(flow, "timeout", code="timeout")
            return
        if follow.request.user != flow.requester:
            _line(flow, f"follow_ignored follow_id={follow.request.id}")  # only the root's sender hands the address in
            continue
        break
    callback = follow.request.body.get("callback")
    if set(follow.request.body) != {"callback"} or not isinstance(callback, str):
        await _fail(flow, "callback", to=follow)
        return
    await flow.confirm(to=follow)  # nothing is exchanged for an agent revoked meanwhile (ADR-4880)
    try:
        code = signin.returned_code(callback, redirect, state)
        refresh = await _exchange(client, code, redirect, verifier)
    except signin.SignInFailed as failed:
        await _fail(flow, failed.reason, to=follow)
        return
    _line(flow, "done")
    done = {"step": "done", "refresh_token": refresh, "client": client, "mailbox": note}
    await flow.respond(done, final=True, to=follow)


HANDLERS: dict[str, Callable[..., Any]] = {KIND: mailbox_signin}
