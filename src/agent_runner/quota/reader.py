"""One read of the Anthropic OAuth usage endpoint with a given subscription token (05-runner.md section 10.6; KOR-50,
ADR-081 sections 2 and 6).

`read(context, token, now)` is the read the operator quota poller (`quota.operator`) shares with the owner quota
polling (`quota.subscription`) - measurement only: a reading marks nothing on this device (ADR-818 section 10), also
the one brought forward after a `429` of the provider (`quota.after_limit`) -: `GET <ANTHROPIC_USAGE_URL>` with
`Authorization: Bearer <token>`, `anthropic-beta: oauth-2025-04-20`, `Accept: application/json`, 8 s timeout, no
redirects. The answer is a `Reading`:

- `200` with a valid document: `readable` with its windows (`parsers.windows_snapshot`, possibly none);
- `401`/`403`: not readable (a setup token may not be accepted by the endpoint, KOR-40);
- anything else (another status, a malformed document, a transport error): None - nothing is known.

`ask(context, token, now)` is the same read with the wait the endpoint demands before the next one: after its own
`429` not before `backoff` = `max(Retry-After, RATE_LIMIT_MIN_S)` (`retry_after`: delta seconds or an HTTP date, at
most `MAX_RETRY_AFTER_S`), the rule of every poll of the usage endpoints (05-runner.md section 10.6); None after any
other answer.

The token is used for this request only and never logged, stored or put into an error. Tests set `quota_options`
(`QuotaOptions`) on the context to inject the HTTP client factory.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from agent_runner.httpshare import AsyncClient, tls_context
from agent_runner.quota.parsers import UsageInvalid, windows_snapshot

TIMEOUT_S = 8.0
OAUTH_BETA = "oauth-2025-04-20"
RATE_LIMIT_MIN_S = 300.0
"""After a `429` of a usage endpoint the next read waits at least this long."""
MAX_RETRY_AFTER_S = 24 * 3600.0
_DELTA_RE = re.compile(r"^[0-9]{1,9}$")


def retry_after(value: str | None, now: float) -> float:
    """Seconds of a `Retry-After` header (delta seconds or HTTP date), 0 when absent or unreadable."""
    if value is None:
        return 0.0
    text = value.strip()
    if _DELTA_RE.fullmatch(text):
        return min(float(text), MAX_RETRY_AFTER_S)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return 0.0
    return min(max(when.timestamp() - now, 0.0), MAX_RETRY_AFTER_S)


def backoff(response: httpx.Response, now: float) -> float:
    """The wait after a `429` of a usage endpoint: `max(Retry-After, RATE_LIMIT_MIN_S)`."""
    return max(retry_after(response.headers.get("retry-after"), now), RATE_LIMIT_MIN_S)


ClientFactory = Callable[[], httpx.AsyncClient]


def default_client() -> httpx.AsyncClient:
    return AsyncClient(
        timeout=TIMEOUT_S, follow_redirects=False, trust_env=False, verify=tls_context(trust_env=False)
    )  # one TLS context per process, not one per read (HOT-63)


@dataclass
class QuotaOptions:
    client: ClientFactory = default_client


@dataclass(frozen=True)
class Reading:
    """What one read found: the windows of the subscription, or `readable` False when the endpoint refused the token."""

    readable: bool
    windows: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    fetched_at: float = 0.0


def client_of(context: Any) -> ClientFactory:
    options = getattr(context, "quota_options", None)
    return options.client if isinstance(options, QuotaOptions) else default_client


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "anthropic-beta": OAUTH_BETA, "Accept": "application/json"}


async def read(context: Any, token: str, now: float) -> Reading | None:
    """The reading of the subscription behind `token` (module docstring)."""
    return (await ask(context, token, now))[0]


async def ask(context: Any, token: str, now: float) -> tuple[Reading | None, float | None]:
    """The reading of the subscription behind `token` and the wait the endpoint demands before the next read
    (module docstring)."""
    try:
        async with client_of(context)() as client:
            response = await client.get(context.config.anthropic_usage_url, headers=headers(token))
    except httpx.HTTPError:
        return None, None
    if response.status_code in (401, 403):
        return Reading(readable=False, fetched_at=now), None
    if response.status_code == 429:
        return None, backoff(response, now)
    if response.status_code != 200:
        return None, None
    try:
        windows = windows_snapshot(response.json())
    except (UsageInvalid, ValueError):
        return None, None
    return Reading(readable=True, windows=tuple(windows), fetched_at=now), None
