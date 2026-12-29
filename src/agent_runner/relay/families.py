"""The provider families of the central model relay and how each injects its credential (ADR-538 section 3a).

A *family* is the unit of ADR-791 - a session is bound to exactly one - with exactly one wire (`wires`). Per access
kind of the hub's order (ADR-818 section 5) it has an *injection*:

- `credential_kind` - the kind of the record the central executor opens for it (`claude_subscription`,
  `anthropic_api_key`, `platform_model_key`; ADR-1027: `openai_api_key`, `openai_subscription`, `google_api_key`,
  `google_subscription`);
- `upstream` - the setting of the central executor that names the provider's base URL (`MODEL_UPSTREAM_*`), read by
  the caller, never by this module;
- `headers(secret)` - the headers that carry the credential (a `Secret` holds the opened value and the record's
  further fields an injection may need, such as an account header of a subscription);
- `betas` - values appended to `anthropic-beta` (the subscription's `oauth-2025-04-20`);
- `paths` - `(wire path, upstream path)` pairs where the provider's path differs from the wire's route (the second
  program's subscription login: `/v1/responses` -> `/responses`, the path its direct form uses,
  `agent_guest.relay_gateway.UPSTREAM_PATHS`); `upstream_path(path)` names the path the relay forwards to.

`upstream_headers(incoming, injection, secret)` is the one place where a credential enters a request: it removes
whatever the request carries that could name a credential, an account or a connection (`STRIPPED`), then adds the
injection.

ADR-1027 registers its families with `register` (`program_families`, at the end of this module); nothing else of the
relay changes for a new family.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.relay import wires

OAUTH_BETA = "oauth-2025-04-20"
STRIPPED = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-goog-api-key",
        "chatgpt-account-id",
        "proxy-authorization",
        "cookie",
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "proxy-connection",
        "expect",
        "accept-encoding",
    }
)
"""Request headers the relay never forwards: every header that can carry a credential (the grant itself arrives in
`authorization`) or name the account of one (`chatgpt-account-id`, which only the injection of the second program's
subscription sets), and the transport and hop-by-hop headers (RFC 9110 section 7.6.1)."""


@dataclass(frozen=True, repr=False)
class Secret:
    """An opened provider credential: the secret value and the further fields of its record; memory only."""

    value: str
    fields: Mapping[str, Any] = field(default_factory=dict)
    record: Mapping[str, Any] | None = None
    """The sealed record `value` was opened from, None for a secret of another store."""
    own: bool = False
    """A further subscription (`shared`) of the session's owner whose sealed use names that person's own sessions."""

    def __repr__(self) -> str:
        return "Secret(<redacted>)"


@dataclass(frozen=True)
class Injection:
    """How one access kind of a family carries its credential (module docstring)."""

    credential_kind: str
    upstream: str
    headers: Callable[[Secret], list[tuple[str, str]]]
    betas: tuple[str, ...] = ()
    paths: tuple[tuple[str, str], ...] = ()

    def upstream_path(self, path: str) -> str:
        """The provider's path of the wire path `path` (module docstring): `path` itself unless `paths` names it."""
        return dict(self.paths).get(path, path)


@dataclass(frozen=True)
class Family:
    """A provider family: its wire and the injection of each access kind it serves."""

    name: str
    wire: wires.Wire
    kinds: Mapping[str, Injection]


def bearer(secret: Secret) -> list[tuple[str, str]]:
    return [("authorization", f"Bearer {secret.value}")]


def api_key(secret: Secret) -> list[tuple[str, str]]:
    return [("x-api-key", secret.value)]


FAMILIES: dict[str, Family] = {
    "claude": Family(
        "claude",
        wires.ANTHROPIC_MESSAGES,
        {
            "subscription": Injection("claude_subscription", "MODEL_UPSTREAM_ANTHROPIC", bearer, (OAUTH_BETA,)),
            "api_key": Injection("anthropic_api_key", "MODEL_UPSTREAM_ANTHROPIC", api_key),
        },
    ),
    "openrouter": Family(
        "openrouter",
        wires.ANTHROPIC_MESSAGES,
        {"platform": Injection("platform_model_key", "MODEL_UPSTREAM_OPENROUTER", bearer)},
    ),
}
"""Every family of this release (ADR-538 section 3a); ADR-1027 adds `openai` and `google`."""


def register(family: Family) -> None:
    """Add a family (ADR-1027); a name that exists already is a programming error."""
    if family.name in FAMILIES:
        raise ValueError(f"family {family.name} exists")
    if family.wire.name not in wires.WIRES:
        raise ValueError(f"wire {family.wire.name} is unknown")
    FAMILIES[family.name] = family


def injection(family: str, kind: str) -> Injection | None:
    """The injection of an access kind of a family, None when the family does not serve the kind."""
    found = FAMILIES.get(family)
    return None if found is None else found.kinds.get(kind)


def upstream_headers(incoming: Iterable[tuple[str, str]], inject: Injection, secret: Secret) -> list[tuple[str, str]]:
    """The headers of the request to the provider (module docstring)."""
    pairs = list(incoming)
    connection = {
        token.strip().lower() for name, value in pairs if name.lower() == "connection" for token in value.split(",")
    }
    betas: list[str] = []
    out: list[tuple[str, str]] = []
    for name, value in pairs:
        lower = name.lower()
        if "\r" in value or "\n" in value or lower in STRIPPED or lower in connection:
            continue
        if lower == "anthropic-beta":
            betas.extend(part.strip() for part in value.split(",") if part.strip())
            continue
        out.append((name, value))
    betas.extend(beta for beta in inject.betas if beta not in betas)
    if betas:
        out.append(("anthropic-beta", ",".join(betas)))
    out.extend(inject.headers(secret))
    return out


# ADR-1027: the families `openai` and `google` of the further agent programs (`program_families`), entered with
# `register` once this module is complete - every relay of this release serves them
from agent_runner.relay import program_families  # noqa: E402 - it registers into this module

program_families.ensure_registered(sys.modules[__name__], wires)
