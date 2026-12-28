"""Where the address of a subscription's account is read from, by provider (ADR-1892 section 6e; ADR-3383, point 2).

Every provider of the registry (`agent_runner.subscription_kinds`) has one entry in `SOURCES`. The runner
(`credentials.addresses`, `quota.addresses`) and the agent tool (`agent_platform.subaddresses`) ask it for the source of
a record's kind and never for the kind itself. An address the opened record keeps (`email`) counts for every provider.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_runner.subscription_kinds import BY_KIND


@dataclass(frozen=True)
class AddressSource:
    """The sources of one provider beside the record's own `email`."""

    token: bool
    """The access token names the account (`crypto.subaddress.token_address`), before the record's `email`."""
    profile: bool
    """The provider's profile endpoint names it (`quota.account.read_address`), when nothing else does."""


SOURCES = {
    "claude": AddressSource(token=False, profile=True),
    "openai": AddressSource(token=True, profile=False),
}


def source_of(kind: str) -> AddressSource:
    """The sources of a subscription record of `kind`."""
    return SOURCES[BY_KIND[kind].family]
