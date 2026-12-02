"""The one request of `loki.query` at the log store (ADR-440 section 4).

`GET {url}/loki/api/v1/query_range` with the query, `start` and `end` in nanoseconds, `limit`, `direction` and the
optional `step`, signed in with HTTP Basic authentication of the owner's login -> `{status, data: {resultType,
result}}`.

There is no other request: the client knows this one path, and only `GET` (a test keeps it so). The request has its
own `TIMEOUT_SECONDS`, redirects are not followed (the login must not travel to another host) and the URL is `https`
(the credential's form). A non-2xx answer is `Refused(status, message)` with the store's message as it sent it (the
log store answers its errors as plain text; a JSON body's `message` or `error` is taken), never the request; a
2xx body that is no JSON object with a `resultType` text and a `result` list is `Refused(status, None)`. A slow or
unreachable store raises `httpx.TimeoutException` / `httpx.TransportError`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from agent_runner.httpshare import tls_context
from agent_runner.loki.access import Login

QUERY_RANGE = "loki/api/v1/query_range"
TIMEOUT_SECONDS = 30.0
transport: httpx.AsyncBaseTransport | None = None
"""Tests replace the transport (None: the network)."""


class Refused(Exception):
    """A non-2xx answer or an unusable body: the HTTP status and the store's message (no platform code of its own)."""

    def __init__(self, status: int, message: str | None) -> None:
        super().__init__(status)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Answer:
    result_type: str
    result: list[Any]


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _message(response: httpx.Response) -> str | None:
    body = _json(response)
    if body is None:
        return response.text
    found = [body.get(key) for key in ("message", "error")] if isinstance(body, dict) else []
    return next((item for item in found if isinstance(item, str)), None)


async def query(login: Login, params: Mapping[str, str]) -> Answer:
    """Run one query (module docstring)."""
    async with httpx.AsyncClient(
        timeout=TIMEOUT_SECONDS,
        transport=transport,
        follow_redirects=False,
        headers={"Accept": "application/json"},
        auth=httpx.BasicAuth(login.user, login.password),
        verify=tls_context(),  # one per process, not one per query (HOT-63)
    ) as client:
        response = await client.get(f"{login.url}/{QUERY_RANGE}", params=dict(params))
    if not response.is_success:
        raise Refused(response.status_code, _message(response))
    body = _json(response)
    data = body.get("data") if isinstance(body, dict) else None
    result_type = data.get("resultType") if isinstance(data, dict) else None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result_type, str) or not isinstance(result, list):
        raise Refused(response.status_code, None)
    return Answer(result_type, result)
