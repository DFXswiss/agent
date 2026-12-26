"""The one request of `loki.query` at the log store (ADR-775 section 4).

`GET {url}/loki/api/v1/query_range` with the query, `start` and `end` in nanoseconds, `limit`, `direction` and the
optional `step`, signed in with HTTP Basic authentication of the hub's login (`config.LokiLogin`) and, when the login
has a Cloudflare Access service token (`config.LokiAccess`), with `CF-Access-Client-Id` and `CF-Access-Client-Secret`
-> `{status, data: {resultType, result}}`.

There is no other request: the client knows this one path, and only `GET` (read only; a test keeps it so). Two
steps:

- `fetch` (on the event loop, network only): the status and the body, read as a stream of at most `MAX_BODY_BYTES`
  (`TooLarge` beyond: the hub never holds more of one answer), all within one total deadline `TIMEOUT_SECONDS`
  (`TimeoutError`; below the runner's 30 s for its request to the hub, so a slow store ends as `timeout` at the hub,
  not as a broken request of the device). Redirects are not followed (the login must not travel to another host);
  the URL is `https` (`config._loki`). A store that cannot be reached raises `httpx.TransportError`. Its time is an
  outbound call of the request (`agent_hub.http.timing.outbound_call`).
- `read` (in a worker thread, CPU only): a non-2xx answer is `Refused(status, message)` with the store's message as it
  sent it, bounded to `MAX_MESSAGE_BYTES` (the log store answers its errors as plain text; a JSON body's `message` or
  `error` is taken); a 2xx body
  that is no JSON object with a `resultType` text and a `result` list is `Refused(status, None)`.

Nothing of the request or the answer is logged; the answer is kept only in memory, until the device took it
(`agent_hub.loki.pending`).
"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

import httpx

from agent_hub.config import LokiLogin
from agent_hub.http import timing

QUERY_RANGE = "loki/api/v1/query_range"
TIMEOUT_SECONDS = 20.0
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_MESSAGE_BYTES = 4096
"""The part of a refusal's body read as its message (`_message`); the hub shows at most `routes.MAX_MESSAGE` of it."""
transport: httpx.AsyncBaseTransport | None = None
"""Tests replace the transport (None: the network)."""


@cache
def tls_context() -> ssl.SSLContext:
    """The process's TLS context of these requests, with httpx's own trust (`SSL_CERT_FILE` and `SSL_CERT_DIR` count as
    they are at the first query). A client without `verify=` loads the whole certificate bundle again, on the event
    loop: about 7 ms of every query (ADR-1191; the runner's `agent_runner.httpshare.tls_context` does the same)."""
    return httpx.create_ssl_context()


class Refused(Exception):
    """A non-2xx answer or an unusable body: the HTTP status and the store's message (no platform code of its own)."""

    def __init__(self, status: int, message: str | None) -> None:
        super().__init__(status)
        self.status = status
        self.message = message


class TooLarge(Exception):
    """The store's answer is longer than `MAX_BODY_BYTES`."""


@dataclass(frozen=True)
class Answer:
    result_type: str
    result: list[Any]


async def _body(response: httpx.Response) -> bytes:
    found = bytearray()
    async for chunk in response.aiter_bytes():
        found += chunk
        if len(found) > MAX_BODY_BYTES:
            raise TooLarge
    return bytes(found)


def _headers(login: LokiLogin) -> dict[str, str]:
    """The request headers: `Accept`, and the Access service token when the login has one."""
    headers = {"Accept": "application/json"}
    if login.access is not None:
        headers["CF-Access-Client-Id"] = login.access.client_id
        headers["CF-Access-Client-Secret"] = login.access.client_secret
    return headers


async def fetch(login: LokiLogin, params: Mapping[str, str]) -> tuple[int, bytes]:
    """The status and the body of one query (module docstring)."""
    with timing.outbound_call():
        return await _fetch(login, params)


async def _fetch(login: LokiLogin, params: Mapping[str, str]) -> tuple[int, bytes]:
    async with (
        asyncio.timeout(TIMEOUT_SECONDS),
        httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            verify=tls_context(),
            follow_redirects=False,
            headers=_headers(login),
            auth=httpx.BasicAuth(login.user, login.password),
        ) as client,
        client.stream("GET", f"{login.url}/{QUERY_RANGE}", params=dict(params)) as response,
    ):
        return response.status_code, await _body(response)


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None


def _message(body: bytes) -> str | None:
    """The store's message of a refusal, bounded before anything scrubs it: at most `MAX_MESSAGE_BYTES` of a plain
    text body are decoded, a JSON message is cut to as many characters."""
    found = _json(body)
    if found is None:
        return body[:MAX_MESSAGE_BYTES].decode("utf-8", "replace")
    texts = [found.get(key) for key in ("message", "error")] if isinstance(found, dict) else []
    text = next((item for item in texts if isinstance(item, str)), None)
    return None if text is None else text[:MAX_MESSAGE_BYTES]


def read(status: int, body: bytes) -> Answer:
    """The query result of a fetched answer (module docstring); `Refused` otherwise."""
    if not 200 <= status < 300:
        raise Refused(status, _message(body))
    found = _json(body)
    data = found.get("data") if isinstance(found, dict) else None
    result_type = data.get("resultType") if isinstance(data, dict) else None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result_type, str) or not isinstance(result, list):
        raise Refused(status, None)
    return Answer(result_type, result)
