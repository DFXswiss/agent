"""What every read of a usage endpoint shares (05-runner.md section 10.6; ADR-081 section 2): the HTTP client
(`default_client`, `client_of`), the headers of the first program's endpoint (`headers`) and the wait it demands before
the next read after its own `429`: `backoff` = `max(Retry-After, RATE_LIMIT_MIN_S)` (`retry_after`: delta seconds or an
HTTP date, at most `MAX_RETRY_AFTER_S`). The pollers read themselves (`quota.subscription`, `quota.further`,
`quota.program_quota`).

A token is used for its request only and never logged, stored or put into an error. Tests set `quota_options`
(`QuotaOptions`) on the context to inject the HTTP client factory.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from agent_runner.httpshare import AsyncClient, tls_context

TIMEOUT_S = 8.0
POLL_S = 900.0
"""How often each subscription and key is read."""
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


def client_of(context: Any) -> ClientFactory:
    options = getattr(context, "quota_options", None)
    return options.client if isinstance(options, QuotaOptions) else default_client


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "anthropic-beta": OAUTH_BETA, "Accept": "application/json"}
