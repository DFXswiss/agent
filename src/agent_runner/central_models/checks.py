"""The check of a model-access record at the central executor (`model.check`, ADR-1027): never on a runner device.

- An API key (`openai_api_key`, `google_api_key`): the provider lists its models with the key - `GET <base>/v1/models`
  with `authorization: Bearer <key>` (family `openai`), `GET <base>/v1beta/models` with `x-goog-api-key: <key>` (family
  `google`). A `2xx` answer is valid, `401`/`403` (and `400` of the `google` API for a malformed key) is not; any other
  answer is `upstream_error`, a transport failure `upstream_unreachable`.
- A subscription login (`openai_subscription`, `google_subscription`): the record opens on this executor, holds a token
  and has not expired. The provider is not asked: the login's token belongs to the agent program's own client, which
  the central executor does not run outside a login (an open owner point of ADR-1027, see the relay's subscription
  route).

The base URL is a setting of the central executor (`MODEL_UPSTREAM_OPENAI`, `MODEL_UPSTREAM_GOOGLE` of step P2,
`config.model_upstream_openai` / `config.model_upstream_google`) with the providers' public addresses as default.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from agent_runner.central_models import records
from agent_runner.crypto import central_credential as fmt
from agent_runner.httpshare import AsyncClient

HTTP_TIMEOUT = 30.0


@dataclass(frozen=True)
class Provider:
    """How a family lists its models with an API key."""

    setting: str
    default: str
    path: str
    header: Callable[[str], tuple[str, str]]
    refused: frozenset[int]


PROVIDERS = {
    fmt.OPENAI_API_KEY: Provider(
        "model_upstream_openai",
        "https://api.openai.com",
        "/v1/models",
        lambda key: ("authorization", f"Bearer {key}"),
        frozenset({401, 403}),
    ),
    fmt.GOOGLE_API_KEY: Provider(
        "model_upstream_google",
        "https://generativelanguage.googleapis.com",
        "/v1beta/models",
        lambda key: ("x-goog-api-key", key),
        frozenset({400, 401, 403}),
    ),
}


class Failed(Exception):
    """A check that ended without a verdict, with the failure code of the device response."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _base(context: Any, provider: Provider) -> str:
    value = getattr(getattr(context, "config", None), provider.setting, None)
    return (value if isinstance(value, str) and value else provider.default).rstrip("/")


async def check(
    context: Any,
    owner: str,
    kind: str,
    *,
    client: Callable[..., Any] = AsyncClient,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Whether the owner's record of `kind` works (module docstring); `Failed` without a verdict,
    `records.NotCentral` on any device but a central executor."""
    try:
        body = await records.opened(context, owner, kind)
    except records.Unavailable:
        raise Failed("credential_missing") from None
    value = records.secret(kind, body)
    if value is None:
        raise Failed("credential_missing")
    if kind in records.SUBSCRIPTION_KINDS:
        return not records.expired(body, now())
    provider = PROVIDERS[kind]
    name, header = provider.header(value)
    try:
        async with client(timeout=HTTP_TIMEOUT, follow_redirects=False) as http:
            answer = await http.get(f"{_base(context, provider)}{provider.path}", headers={name: header})
    except httpx.HTTPError:
        raise Failed("upstream_unreachable") from None
    if 200 <= answer.status_code < 300:
        return True
    if answer.status_code in provider.refused:
        return False
    raise Failed("upstream_error")
