"""The provider's own sign-in of a mailbox (ADR-904 stage S2c; 05-runner.md section 12.2).

A mailbox whose provider allows only its own sign-in holds `oauth {token_url, client_id, client_secret?, refresh_token,
scope?}` in place of `imap_password` (`contracts/credentials/mailbox.json`): the owner signed in once with the owner's
own client at the provider (`agent-platform mailbox signin`). `access(context, mailbox, operation_id)` is the one
function of the mailbox path that turns it into a short-lived access token at every use - `mail.find` calls it, and
every later operation on a released mailbox (the writing operations of stage S2a) calls the same function:

1. **Addresses.** The token endpoint must be an `https` address (`vaultuse.web.target`), and the token endpoint's host
   and the IMAP host must each resolve to public internet addresses only (`vaultuse.web.public`, the rule of the web
   request: no private, loopback, link-local, multicast or IPv4-embedding address); the connections go to the first
   checked address, with the host as the TLS server name (no second resolution). Otherwise `rights_denied` (`PRIVATE`)
   or `upstream_error` (`UNRESOLVED`, `ADDRESS`) - before anything is sent.
2. **Token request.** One `POST` of the form `grant_type=refresh_token` with the refresh token, the client ID, the
   client secret when the owner's client has one, and the scope when the record names one; `Accept:
   application/json`; within `TOKEN_TIMEOUT_S`, no redirect followed, no environment proxy, the device's trust store
   (as the IMAP connection), the answer read up to `MAX_TOKEN_ANSWER_BYTES`. Neither the request nor the answer is
   logged.
3. **Answer.** `200` with an `access_token` of printable ASCII gives the token. `400`/`401` naming `invalid_grant`
   (the owner revoked the sign-in, the refresh token expired or was rotated away) is `upstream_error` `SIGN_IN_AGAIN`
   with the remedy; `invalid_client` and `unauthorized_client` are `upstream_error` `CLIENT`; any other answer, one
   out of form or larger than the bound is `upstream_error` `PROVIDER`. No answer in time is `timeout` (retryable); a
   connection or TLS failure `upstream_error` `UNREACHABLE` (retryable). Before the request left nothing is consumed;
   after it left a lost answer may have rotated the refresh token at the provider - the next use then says so with
   `SIGN_IN_AGAIN`.
4. **Rotation.** An answer with a new `refresh_token` is stored back at once, before the token is used: the opened
   body with the new refresh token is sealed as the record's next version under the owner's newest `CK` epoch (author
   this device, `cache.seal`) and written with `PUT /v1/device/mailboxes/{id}` naming the operation - the hub decides
   whether this device may (an open `mail.find` it executes, of a workgroup the record's release mirror names; rule
   E-76) and sees only ciphertext. A `version_conflict` (the owner changed the mailbox meanwhile) reads the record
   again: while it still holds the refresh token this use replaced, the new one is merged into it and written again
   (at most `cache.PUT_ATTEMPTS` times); a record that holds another refresh token (the owner signed in again) or is
   gone keeps what it holds. A write that fails otherwise is a fact line; the read goes on with the access token.

The device keeps nothing: no token is cached and nothing is scheduled - every use asks the provider anew, so no timing
decision lies on the device. The tokens exist in memory only for the request and the seal; no message, log line,
audit row or answer carries a token, the client secret, the token endpoint or the IMAP host.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.httpshare import tls_context
from agent_runner.mail.mailboxes import KIND, LIST_TARGET, Grant, Mailbox
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vaultuse import web

TOKEN_TIMEOUT_S = 30.0
MAX_TOKEN_ANSWER_BYTES = 64 * 1024
TOKEN_RE = re.compile(r"[!-~]{1,4096}")
PUT_TARGET = "/v1/device/mailboxes/{id}"
FORM = "application/x-www-form-urlencoded"
REFUSED_GRANT = "invalid_grant"
REFUSED_CLIENT = frozenset({"invalid_client", "unauthorized_client"})

SIGN_IN_AGAIN = (
    "The mailbox's provider no longer accepts its sign-in (revoked or expired); its owner signs in again with"
    " agent-platform mailbox signin --id {id}."
)
CLIENT = (
    "The mailbox's provider refused the owner's client registration; its owner checks the client at the provider and"
    " signs in again with agent-platform mailbox signin --id {id}."
)
PROVIDER = "The mailbox's provider did not issue an access token; try again later."
ADDRESS = (
    "The mailbox's token endpoint is not an https address the platform can use; its owner signs in again with"
    " agent-platform mailbox signin --id {id}."
)
PRIVATE = (
    "The mailbox's token endpoint or IMAP host resolves to a network that is not the public internet; the platform"
    " signs in to mailboxes only at public addresses. Nothing was sent."
)
UNRESOLVED = "The mailbox's token endpoint or IMAP host could not be resolved; try again later."
UNREACHABLE = "The mailbox's token endpoint could not be reached (connection or TLS failed); try again later."
SLOW = "The mailbox's token endpoint did not answer in time; try again later."

TRANSPORT: httpx.AsyncBaseTransport | None = None
"""The transport of the token request (None: httpx's own; a test sets one that fails on purpose)."""


@dataclass(frozen=True)
class Access:
    """A short-lived access token and the checked public address of the IMAP host."""

    token: str = field(repr=False)
    address: str


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.mail_oauth {text}\n")
    context.log.flush()


async def checked(host: str, port: int) -> str:
    """The first of the host's addresses when all are public (module docstring, step 1)."""
    try:
        return await web.address(web.Target(host.lower(), port, "/"))
    except web.Failed:
        raise OperationFailed("upstream_error", retryable=True, message=UNRESOLVED) from None
    except CheckFailed:
        raise OperationFailed("rights_denied", message=PRIVATE) from None


def _form(fields: Mapping[str, Any]) -> bytes:
    form = {"grant_type": "refresh_token", "refresh_token": str(fields["refresh_token"])}
    form["client_id"] = str(fields["client_id"])
    if "client_secret" in fields:
        form["client_secret"] = str(fields["client_secret"])
    if "scope" in fields:
        form["scope"] = str(fields["scope"])
    return urlencode(form).encode()


async def _read(response: httpx.Response) -> bytes | None:
    """The answer's body as received, None when it is larger than `MAX_TOKEN_ANSWER_BYTES`."""
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data += chunk
        if len(data) > MAX_TOKEN_ANSWER_BYTES:
            return None
    return bytes(data)


async def _post(target: web.Target, address: str, body: bytes) -> tuple[int, dict[str, Any]]:
    """The token request (module docstring, step 2): the status and the answer's JSON object (empty when it is none)."""
    host = target.host if target.port == 443 else f"{target.host}:{target.port}"
    headers = {"Host": host, "Content-Type": FORM, "Accept": "application/json"}
    host_part = f"[{address}]" if ":" in address else address
    try:
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(TOKEN_TIMEOUT_S),
                follow_redirects=False,
                trust_env=False,
                verify=tls_context(),
                transport=TRANSPORT,
            ) as client,
            client.stream(
                "POST",
                f"https://{host_part}:{target.port}{target.path}",
                headers=headers,
                content=body,
                extensions={"sni_hostname": target.host},
            ) as response,
        ):
            raw = await _read(response)
            status = response.status_code
    except httpx.TimeoutException:
        raise OperationFailed("timeout", retryable=True, message=SLOW) from None
    except httpx.HTTPError:
        raise OperationFailed("upstream_error", retryable=True, message=UNREACHABLE) from None
    if raw is None:
        return status, {}
    try:
        found = json.loads(raw)
    except ValueError:
        return status, {}
    return status, found if isinstance(found, dict) else {}


def _refusal(status: int, answer: Mapping[str, Any], record_id: str) -> OperationFailed:
    """The failure of an answer without a usable access token (module docstring, step 3)."""
    error = answer.get("error") if status in (400, 401) else None
    if error == REFUSED_GRANT:
        return OperationFailed("upstream_error", message=SIGN_IN_AGAIN.format(id=record_id))
    if error in REFUSED_CLIENT:
        return OperationFailed("upstream_error", message=CLIENT.format(id=record_id))
    transient = status == 200 or status >= 500 or status == 429
    return OperationFailed("upstream_error", retryable=transient, message=PROVIDER)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and TOKEN_RE.fullmatch(value) else None


async def access(context: Any, mailbox: Mailbox, operation_id: str, wg_id: str) -> Access:
    """A short-lived access token for the mailbox's provider sign-in (module docstring); `OperationFailed` otherwise.
    The mailbox must carry a `grant` (`mailboxes.Mailbox.grant`); `operation_id` is the operation that uses it and
    `wg_id` its workgroup (the hub decides a write-back on both)."""
    grant = mailbox.grant
    assert grant is not None
    fields = grant.body["oauth"]
    target = web.target(fields.get("token_url"))
    if target is None:
        raise OperationFailed("upstream_error", message=ADDRESS.format(id=mailbox.id))
    token_address = await checked(target.host, target.port)
    imap_address = await checked(mailbox.server.host, mailbox.server.port)
    status, answer = await _post(target, token_address, _form(fields))
    try:
        token = _text(answer.get("access_token")) if status == 200 else None
        if token is None:
            raise _refusal(status, answer, mailbox.id)
        rotated = _text(answer.get("refresh_token"))
        if rotated is not None and rotated != fields["refresh_token"]:
            await store(context, mailbox, operation_id, rotated, wg_id)
    finally:
        answer.clear()
    return Access(token, imap_address)


def _with(body: Mapping[str, Any], refresh_token: str) -> dict[str, Any]:
    """`body` with the new refresh token in its `oauth`."""
    return {**body, "oauth": {**body["oauth"], "refresh_token": refresh_token}}


async def _put(context: Any, mailbox: Mailbox, operation_id: str, version: int, body: Mapping[str, Any]) -> bool:
    """Seal and write `body` as the version after `version`; False after a `version_conflict`."""
    record = await cache.seal(context, mailbox.owner_id, KIND, mailbox.id, version=version, body=body)
    out = {"owner_id": mailbox.owner_id, "record": record, "expected_version": version, "operation_id": operation_id}
    target = PUT_TARGET.format(id=mailbox.id)
    try:
        await cache._sync(context).client.request("PUT", target, out)
    except HubRefusal as refusal:
        if refusal.code == "version_conflict":
            return False
        raise
    return True


async def _current(context: Any, mailbox: Mailbox, wg_id: str) -> Grant | None:
    """The record as the hub holds it now (the workgroup list), opened; None when it is gone or does not open."""
    answer = await cache._sync(context).client.request("GET", f"{LIST_TARGET}?wg_id={wg_id}")
    items = answer.get("mailboxes") if isinstance(answer, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("id") == mailbox.id and item.get("owner_id") == mailbox.owner_id:
            try:
                body = await cache._open(context, mailbox.owner_id, KIND, item.get("record"))
            except CredentialUnavailable:
                return None
            return Grant(body, int(item["record"]["header"]["version"]))
    return None


async def store(context: Any, mailbox: Mailbox, operation_id: str, rotated: str, wg_id: str) -> bool:
    """Store the rotated refresh token back (module docstring, step 4); True when the hub holds it."""
    grant = mailbox.grant
    assert grant is not None
    replaced = grant.body["oauth"]["refresh_token"]
    current: Grant | None = grant
    try:
        for _attempt in range(cache.PUT_ATTEMPTS):
            if current is None or current.body.get("oauth", {}).get("refresh_token") != replaced:
                _line(context, f"rotation_kept id={mailbox.id} reason=newer_sign_in")
                return False
            if await _put(context, mailbox, operation_id, current.version, _with(current.body, rotated)):
                _line(context, f"rotation_stored id={mailbox.id} version={current.version + 1}")
                return True
            current = await _current(context, mailbox, wg_id)
    except (CredentialUnavailable, HubRefusal, HubTransportError) as exc:
        detail = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
        _line(context, f"rotation_unsaved id={mailbox.id} error={type(exc).__name__}{detail}")
        return False
    _line(context, f"rotation_unsaved id={mailbox.id} error=version_conflict")
    return False
