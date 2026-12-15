"""The web request with a vault item (`web.request`, ADR-101 decision 2, ADR-904 stage S1b; 05-runner.md section
12.3b): the request's rules, the placement of the secret, the one HTTPS request and the masked answer.

**Parameters** (`contracts/ops/web.request.params.json`; `check` adds the rules between fields, `params_invalid` with
pointers): `item` (the item's ID), `url` (`https`, a host name or IPv4 address, no user part, no fragment), `method`
(`GET` by default, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`; no `body` with `GET` or `HEAD`), `place` (`header`,
`query` or `basic`: a choice among the places the item's owner named), `headers` (at most `MAX_HEADERS` further
headers; no hop-by-hop, framing or `Accept-Encoding` header, each name once), `body` (text, at most `MAX_REQUEST_BODY`
characters) and `timeout_seconds` (1 to `MAX_TIMEOUT`, default `DEFAULT_TIMEOUT`). A write that would take a pull
request out of draft is refused `rights_denied` with `ready_rule=ready_not_permitted` (`ready_refusal`, ADR-1298).

**Placement** (`prepare`, with the opened item): the owner of the item fixes where its secret goes; the session never
names a header or parameter for it and may at most choose among the places the owner named (`PLACE_ITEM` otherwise).

- `api_key`: in the header its `header` field names, with its `prefix` field before the key (default: `Bearer ` for
  `Authorization`, nothing for any other header), and/or in the query parameter its `query` field names. An item that
  names neither goes in `Authorization: Bearer`. With both, `place` chooses (default `header`). The header must be a
  token and prefix and key printable ASCII without a space at either end, the query parameter a token and the path
  with the encoded key at most `MAX_PLACED_PATH` characters (`UNUSABLE_FIELD` otherwise, before anything is sent).
- `login`: `basic` only (the default): HTTP basic authentication with the item's `username` (empty when it has none)
  and `password`.

The secret goes only to the address the item names: the item's `url` must name the same origin (`https`, host, port) as
the request - an item without `url` is never sent (`rights_denied`, `NO_ORIGIN`; `ORIGIN` for another origin). So a
session can never send a key to a host of its own choice. The header or query parameter the secret goes in must not be
given by the session as well (`DOUBLE`).

**The request** (`send`): the host is resolved on this device, and every address must be a public internet address
(`ipaddress` `is_global`, no multicast; an IPv4-mapped IPv6 address counts as its IPv4 address; NAT64, 6to4 and
IPv4-compatible IPv6 addresses, which embed an IPv4 address, are refused) - else `rights_denied` (`PRIVATE`), so the
executing device never reaches its own network, the hub or a metadata service. The connection goes to the first checked
address (no second resolution), with the host as `Host` and as the TLS server name, whose certificate is verified
with the process's one TLS context (`httpshare.tls_context`, HOT-63). No environment proxy is used. A redirect is
never followed: its answer (status, `Location`) is the result. The request asks for the body as stored
(`Accept-Encoding: identity`), and the body is read as it comes (`aiter_raw`), so `MAX_READ_BYTES` bounds the bytes
received; an answer in another `Content-Encoding` is `upstream_error` (`ENCODED`), never decompressed. Everything ends
within `timeout_seconds`. The records of the HTTP client's loggers (httpx and httpcore, `CLIENT_LOGGERS`) that hold a
form of a secret of a request in flight are dropped (`_NoSecretRecords`), so a key in the query is never logged.

**The answer** (`contracts/ops/web.request.result.json`): `status`, at most `MAX_ANSWER_HEADERS` headers (each value at
most `MAX_HEADER_VALUE` characters), the body as text (UTF-8, invalid bytes replaced) within `MAX_ANSWER_BYTES`,
`body_bytes` (the bytes read), `truncated` and `masked`: every occurrence of the secret - as it is, URL-encoded,
Base64 (also of `username:password`) and JSON-escaped - is replaced by `[hidden]` in the headers and the body before
anything is cut, and `masked` counts them. When the read stopped at `MAX_READ_BYTES`, the last bytes that could hold the
start of a secret are dropped first. Any HTTP status is an answer, not a failure.

**Failures** (`Failed`): no answer in time -> `timeout`; a connection or TLS failure or a host that does not resolve
-> `upstream_error`; both are retried only for `GET` and `HEAD` (a repeated `POST` could act twice). An answer in
another encoding (`ENCODED`) and an address the HTTP client refuses (`INVALID`) are `upstream_error` and never retried
(`retryable` False): each retry would fail the same way and send the secret again. No failure message carries the
address, a header or the secret.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import socket
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urlsplit

import httpx

from agent_runner.httpshare import tls_context
from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import address as address_rule  # `address` is this module's checked address below
from agent_runner.vaultuse.item import Opened

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
RETRIED = frozenset({"GET", "HEAD"})
"""The methods whose failure is retried (a repeated request changes nothing)."""
PLACES = ("header", "query", "basic")
MAX_URL = 2048
MAX_HEADERS = 20
MAX_HEADER_VALUE = 1024
MAX_REQUEST_BODY = 65536
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 60
MAX_READ_BYTES = 1024 * 1024
MAX_ANSWER_BYTES = 200 * 1024
MAX_ANSWER_HEADERS = 50
HIDDEN = "[hidden]"
TOKEN_RE = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}")
"""A header or query parameter name (an HTTP token)."""
VALUE_RE = re.compile(r"([!-~]([ -~]{0,1022}[!-~])?)?")
"""A header value of the session: printable ASCII without a space at either end (the HTTP client refuses one only
after the connection is open), or empty."""
URL_RE = re.compile(r"https://[!-~]{1,2040}")
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,62})(\.[a-z0-9]([a-z0-9-]{0,62}))*")
SECRET_HEADER_RE = re.compile(r"[!-~]([ -~]{0,16382}[!-~])?")
"""The placed header value (prefix and key): printable ASCII without a space at either end, refused before anything is
sent (`UNUSABLE_FIELD`) - the HTTP client would refuse it only after the connection, and log it."""
MAX_PLACED_PATH = 8192
"""The path with the query once the key is in it: a longer one (a long or non-ASCII key, encoded) is refused before
anything is sent, below the HTTP client's own limit of a URL."""
FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "expect",
        "proxy-authorization",
        "proxy-connection",
        "accept-encoding",
    }
)
"""Headers the session may not set: the device sets the host, the framing and the encoding itself (the body as
stored, so the read bound holds), hop-by-hop headers are not end to end."""
DEFAULT_HEADER = "Authorization"
BEARER = "Bearer "
IDENTITY = "identity"

PLACE_KIND = "A vault item of kind {kind} goes only as {place}; choose place {place}."
PLACE_ITEM = "The vault item's owner named only {places} for its key; choose one of them or leave place out."
UNUSABLE_FIELD = (
    "The vault item's key, prefix, header or query parameter cannot be sent as named; nothing was sent. The owner"
    " stores it again with agent-platform vault rotate."
)
ENCODED = "The address answered in an encoding it was not asked for; the answer was not read."
INVALID = "The address with the secret in place is not a URL the platform can send; nothing was sent."
DOUBLE = "The secret's {where} is also among headers or in the address; name it once."
NO_ORIGIN = (
    "The vault item names no address (url) it may be sent to; nothing was sent. The owner adds the url with"
    " agent-platform vault rotate."
)
ORIGIN = "The request's address is not on the address the vault item names; nothing was sent."
PRIVATE = (
    "The address resolves to a network that is not the public internet; the platform sends vault items only to public"
    " addresses. Nothing was sent."
)
UNRESOLVED = "The address's host name could not be resolved; nothing was sent."
UNREACHABLE = "The address could not be reached (connection or TLS failed)."
SLOW = "The address did not answer in time."


@dataclass(frozen=True)
class Target:
    """The checked address of a request: its host (lower case), port and the path with its query."""

    host: str
    port: int
    path: str

    @property
    def origin(self) -> tuple[str, int]:
        return self.host, self.port


@dataclass(frozen=True)
class Prepared:
    """One request ready to be sent: the target, method, headers, body and the secrets to mask (never printed)."""

    target: Target
    method: str
    headers: Mapping[str, str] = field(repr=False)
    body: bytes = field(repr=False)
    secrets: tuple[str, ...] = field(repr=False)
    timeout: float = DEFAULT_TIMEOUT


class Failed(Exception):
    """The request failed before an answer: `code` (`timeout`, `upstream_error`), the sentence, and whether a retry
    could help (False: it would fail the same way and send the secret again)."""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retryable = retryable


def target(url: object) -> Target | None:
    """The address of `url` (module docstring), None for any other value."""
    if not isinstance(url, str) or len(url) > MAX_URL or URL_RE.fullmatch(url) is None:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port or 443
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username is not None or parts.fragment or "#" in url:
        return None
    if HOST_RE.fullmatch(host) is None or len(host) > 253:
        return None
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(host, port, path)


def _pointer(name: str) -> str:
    return f"/params/{name}"


def _header_names(headers: Mapping[str, Any]) -> list[str]:
    return [name.lower() for name in headers]


def check(params: Mapping[str, Any]) -> None:
    """The rules between the fields of `web.request` (module docstring); `CheckFailed` `params_invalid`."""
    bad: list[str] = []
    if target(params["url"]) is None:
        bad.append(_pointer("url"))
    if "body" in params and params.get("method", "GET") in ("GET", "HEAD"):
        bad.append(_pointer("body"))
    names = _header_names(params.get("headers", {}))
    if any(name in FORBIDDEN_HEADERS for name in names) or len(set(names)) != len(names):
        bad.append(_pointer("headers"))
    if bad:
        raise CheckFailed("params_invalid", pointers=bad, message="The parameters of the web request do not fit.")
    refused = ready_refusal(params)
    if refused is not None:
        raise CheckFailed("rights_denied", pointers=[_pointer("body")], message=refused)


def ready_refusal(params: Mapping[str, Any]) -> str | None:
    """The Ready rule's refusal of a web request (ADR-1298, `ready_shapes.web_refusal`): a write that would take a pull
    request out of draft - the GraphQL mutation `markPullRequestReadyForReview` in any decoded text of its body or
    query, `createPullRequest` named in any of them, or a REST create or update of a pull request that is not
    `draft: true` - on any host and in any reading of the path's percent escapes. A request with a vault item never
    passes the Ready rule, so it is always refused."""
    from agent_runner.github import label_names, ready_shapes  # noqa: PLC0415 - the vault keeps GitHub's imports lazy
    from agent_runner.github.review_once import web_texts  # noqa: PLC0415

    found = target(params["url"])
    if found is None:  # `check` refuses such an address first; called on its own, it refuses too (fail closed)
        return ready_shapes.MESSAGE
    path, query = found.path.partition("?")[0], urlsplit(str(params["url"])).query
    body, method = str(params.get("body", "")), str(params.get("method", "GET"))
    texts = web_texts(body, query)
    readings, escaped = label_names.readings(path)
    github = github_api(found.host, readings, escaped)
    for reading in readings:
        refused = ready_shapes.web_refusal(method, reading, body, texts, query, github=github)
        if refused is not None:
            return refused
    return None


ENTERPRISE_RE = re.compile(r"/api/(?:v3(?:/|$)|graphql(?:/|$))", re.IGNORECASE)
"""The API paths of a GitHub Enterprise server (`/api/v3/...` and `/api/graphql`), on any host."""


def github_api(host: str, readings: list[str], escaped: bool) -> bool:
    """Whether a `web.request` goes to a GitHub API (ADR-1298 decision 7): GitHub's own API host
    (`review_once.github_hosts`, which `review_once.graphql_write` tells a GitHub request by), or a path that is a GitHub
    Enterprise server's API in any reading of its percent escapes (`ENTERPRISE_RE`; the formal check knows no
    configured API of the runner, so every such host counts), or a path still escaped (fail closed)."""
    from agent_runner.github.review_once import github_hosts  # noqa: PLC0415 - the vault keeps GitHub's imports lazy

    if host.lower() in github_hosts(None):
        return True
    return escaped or any(ENTERPRISE_RE.match(reading) for reading in readings)


def headers_valid(value: object) -> bool:
    """`headers`: at most `MAX_HEADERS` names (tokens) with printable ASCII values."""
    return (
        isinstance(value, dict)
        and len(value) <= MAX_HEADERS
        and all(
            isinstance(name, str)
            and TOKEN_RE.fullmatch(name) is not None
            and isinstance(text, str)
            and VALUE_RE.fullmatch(text) is not None
            for name, text in value.items()
        )
    )


def _origin(fields: Mapping[str, str], wanted: Target) -> None:
    """The item's `url` names the request's origin (module docstring); `CheckFailed` `rights_denied` otherwise."""
    if "url" not in fields:
        raise CheckFailed("rights_denied", message=NO_ORIGIN)
    found = target(fields["url"])
    if found is None or found.origin != wanted.origin:
        raise CheckFailed("rights_denied", message=ORIGIN)


def _refused(message: str) -> CheckFailed:
    return CheckFailed("params_invalid", message=message)


def places(fields: Mapping[str, str]) -> tuple[str, ...]:
    """The places the owner of an `api_key` item named for its key (module docstring), `header` first."""
    named = tuple(place for place in ("header", "query") if place in fields)
    return named or ("header",)


def _place(params: Mapping[str, Any], fields: Mapping[str, str]) -> str:
    """The place of the key: the session's `place` when the owner named it, else the owner's first."""
    named = places(fields)
    place = params.get("place", named[0])
    if place not in named:
        if place == "basic":
            raise _refused(PLACE_KIND.format(kind="api_key", place=" or ".join(named)))
        raise _refused(PLACE_ITEM.format(places=" and ".join(named)))
    return str(place)


def prepare(params: Mapping[str, Any], item: Opened) -> Prepared:
    """The request with the secret in place (module docstring); `CheckFailed` when the item does not fit."""
    wanted = target(params["url"])
    if wanted is None:  # the formal check refused it already
        raise _refused("The address is not a valid https address.")
    _origin(item.fields, wanted)
    method = str(params.get("method", "GET"))
    headers = {str(name): str(value) for name, value in params.get("headers", {}).items()}
    names = set(_header_names(headers))
    path = wanted.path
    fields = item.fields
    if item.kind == "login":
        place = params.get("place", "basic")
        if place != "basic":
            raise _refused(PLACE_KIND.format(kind=item.kind, place="basic"))
        user, password = fields.get("username", ""), fields["password"]
        pair = f"{user}:{password}"
        if "authorization" in names:
            raise _refused(DOUBLE.format(where="header"))
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
        secrets: tuple[str, ...] = (password, pair)
    else:
        key, place = fields["key"], _place(params, fields)
        if place == "query":
            name = fields["query"]
            if TOKEN_RE.fullmatch(name) is None:
                raise CheckFailed("not_found", message=UNUSABLE_FIELD)
            query = parse_qsl(path.partition("?")[2], keep_blank_values=True)
            if any(found == name for found, _value in query):
                raise _refused(DOUBLE.format(where="query parameter"))
            path += ("&" if "?" in path else "?") + f"{quote_plus(name)}={quote(key, safe='')}"
            if len(path) > MAX_PLACED_PATH:
                raise CheckFailed("not_found", message=UNUSABLE_FIELD)
        else:
            name = fields.get("header", DEFAULT_HEADER)
            prefix = fields.get("prefix", BEARER if name.lower() == "authorization" else "")
            if TOKEN_RE.fullmatch(name) is None or SECRET_HEADER_RE.fullmatch(prefix + key) is None:
                raise CheckFailed("not_found", message=UNUSABLE_FIELD)
            if name.lower() in names:
                raise _refused(DOUBLE.format(where="header"))
            headers[name] = prefix + key
        secrets = (key,)
    body = str(params.get("body", "")).encode()
    timeout = float(params.get("timeout_seconds", DEFAULT_TIMEOUT))
    return Prepared(Target(wanted.host, wanted.port, path), method, headers, body, secrets, timeout)


async def resolve(host: str, port: int) -> list[str]:
    """The addresses of the host (`socket.getaddrinfo` of the event loop), in its order."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def address(wanted: Target) -> str:
    """The checked address the request connects to (module docstring)."""
    try:
        found = await resolve(wanted.host, wanted.port)
    except OSError:
        raise Failed("upstream_error", UNRESOLVED) from None
    if not found:
        raise Failed("upstream_error", UNRESOLVED)
    if not all(address_rule.public(item) for item in found):
        raise CheckFailed("rights_denied", message=PRIVATE)
    return found[0]


def variants(secrets: tuple[str, ...]) -> list[str]:
    """Every form of the secrets that is masked, longest first (module docstring)."""
    found: set[str] = set()
    for secret in secrets:
        raw = secret.encode()
        standard = base64.b64encode(raw).decode("ascii")
        found |= {
            secret,
            quote(secret, safe=""),
            quote_plus(secret),
            standard,
            standard.rstrip("="),
            base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="),
            json.dumps(secret)[1:-1],
        }
    return sorted((item for item in found if item), key=lambda item: (-len(item), item))


def masked(text: str, forms: list[str]) -> tuple[str, int]:
    """`text` with every form replaced by `HIDDEN`, and how many were replaced."""
    count = 0
    for form in forms:
        found = text.count(form)
        if found:
            count += found
            text = text.replace(form, HIDDEN)
    return text, count


def _cut(text: str, limit: int) -> tuple[str, bool]:
    raw = text.encode()
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", "ignore"), True


def answer(
    status: int, headers: list[tuple[str, str]], body: bytes, *, stopped: bool, forms: list[str]
) -> dict[str, Any]:
    """The result object (module docstring): masked first, then cut."""
    hidden, read = 0, len(body)
    if stopped:  # the last bytes may hold the start of a secret the read cut off
        body = body[: max(0, read - max((len(form.encode()) for form in forms), default=0))]
    shown: list[list[str]] = []
    for name, value in headers[:MAX_ANSWER_HEADERS]:
        text, count = masked(value, forms)
        hidden += count
        shown.append([name[:MAX_HEADER_VALUE], text[:MAX_HEADER_VALUE]])
    text, count = masked(body.decode("utf-8", "replace"), forms)
    hidden += count
    text, cut = _cut(text, MAX_ANSWER_BYTES)
    return {
        "status": status,
        "headers": shown,
        "body": text,
        "body_bytes": read,
        "truncated": stopped or cut or len(headers) > MAX_ANSWER_HEADERS,
        "masked": hidden,
    }


TRANSPORT: httpx.AsyncBaseTransport | None = None
"""The transport of the request client (None: httpx's own; a test sets a mock)."""
_IN_FLIGHT: Counter[str] = Counter()
"""Every form of the secrets of the requests in flight (module docstring), with how many requests hold it."""


class _NoSecretRecords(logging.Filter):
    """Drops the records of the HTTP client's loggers that hold a form of a secret in flight (httpx logs the request
    URL, with its query, at INFO; httpcore logs headers and refused values at DEBUG); every other record passes, and no
    logger's level changes (as `telegram.client`). A logger's filter runs only for the records logged to that logger
    itself, so it sits on each of them (`CLIENT_LOGGERS`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        return not any(form in text for form in list(_IN_FLIGHT))


CLIENT_LOGGERS = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
)
"""The loggers httpx and httpcore write to."""
for _name in CLIENT_LOGGERS:
    logging.getLogger(_name).addFilter(_NoSecretRecords())


@contextmanager
def _in_flight(forms: list[str]) -> Iterator[None]:
    held = Counter(forms)
    _IN_FLIGHT.update(held)
    try:
        yield
    finally:
        _IN_FLIGHT.subtract(held)
        for form in [form for form, count in _IN_FLIGHT.items() if count <= 0]:
            del _IN_FLIGHT[form]


def _url(found: str, wanted: Target) -> str:
    host = f"[{found}]" if ":" in found else found
    return f"https://{host}:{wanted.port}{wanted.path}"


async def _read(response: httpx.Response) -> tuple[bytes, bool]:
    """The body as received (no decoding: the bound counts the bytes on the wire) and whether the read stopped."""
    if response.headers.get("content-encoding", "").strip().lower() not in ("", IDENTITY):
        raise Failed("upstream_error", ENCODED, retryable=False)
    data = bytearray()
    async for chunk in response.aiter_raw():
        data += chunk
        if len(data) > MAX_READ_BYTES:
            return bytes(data[:MAX_READ_BYTES]), True
    return bytes(data), False


async def send(prepared: Prepared) -> dict[str, Any]:
    """Send the request and return the masked answer (module docstring); `Failed` or `CheckFailed` otherwise."""
    wanted = prepared.target
    headers = dict(prepared.headers)
    headers["Host"] = wanted.host if wanted.port == 443 else f"{wanted.host}:{wanted.port}"
    headers["Accept-Encoding"] = IDENTITY
    forms = variants(prepared.secrets)
    try:
        async with asyncio.timeout(prepared.timeout):
            connect = await address(wanted)
            with _in_flight(forms):
                async with (
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(prepared.timeout),
                        follow_redirects=False,
                        trust_env=False,
                        verify=tls_context(trust_env=False),  # one per process, not one per client (HOT-63)
                        transport=TRANSPORT,
                    ) as client,
                    client.stream(
                        prepared.method,
                        _url(connect, wanted),
                        headers=headers,
                        content=prepared.body or None,
                        extensions={"sni_hostname": wanted.host},
                    ) as response,
                ):
                    body, stopped = await _read(response)
                    found = list(response.headers.multi_items())
                    status = response.status_code
    except (TimeoutError, httpx.TimeoutException):
        raise Failed("timeout", SLOW) from None
    except httpx.InvalidURL:  # not an `HTTPError`: the address with the key in place is no URL the client takes
        raise Failed("upstream_error", INVALID, retryable=False) from None
    except httpx.HTTPError:
        raise Failed("upstream_error", UNREACHABLE) from None
    return answer(status, found, body, stopped=stopped, forms=forms)
