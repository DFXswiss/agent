"""The registry of the subscription kinds (ADR-3383).

`contracts/subscriptions/kinds.json` is the only place that names a kind of subscription; the hub and the runner each
ship a byte copy of it and of this module (`python3 scripts/subscription_kinds.py`, part of `make platform-lint`, keeps
them equal). Code that needs a kind takes it from a record or from here and treats every entry the same; it exports no
name for a single one, so a provider added to the registry is served by every reader at once.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from types import MappingProxyType

REGISTRY_FILE = "subscription_kinds.json"
"""The registry this package ships (package data), a byte copy of `contracts/subscriptions/kinds.json`."""


@dataclass(frozen=True)
class SubscriptionKind:
    """One entry of the registry."""

    kind: str
    """The credential record kind of the subscription."""
    family: str
    """The provider family of its models, which also names the provider's adapter modules."""
    program: str
    """The agent program that runs on it, as the hub and the device state name it."""
    agent: str
    """The agent name a person chooses, as the tool and the API name it."""
    api_key_kind: str
    """The credential record kind of an API key of the same provider."""
    name: str
    """The subscription as a person reads it."""
    company: str
    """The provider behind it, by whose name its API keys go."""


def load() -> tuple[SubscriptionKind, ...]:
    """The entries of the shipped registry, in its order."""
    file = resources.files(__name__.partition(".")[0]) / REGISTRY_FILE
    return tuple(SubscriptionKind(**entry) for entry in json.loads(file.read_text(encoding="utf-8"))["kinds"])


SUBSCRIPTIONS = load()
SUBSCRIPTION_KINDS = frozenset(entry.kind for entry in SUBSCRIPTIONS)
API_KEY_KINDS = frozenset(entry.api_key_kind for entry in SUBSCRIPTIONS)
BY_KIND = MappingProxyType({entry.kind: entry for entry in SUBSCRIPTIONS})
BY_FAMILY = MappingProxyType({entry.family: entry for entry in SUBSCRIPTIONS})
BY_PROGRAM = MappingProxyType({entry.program: entry for entry in SUBSCRIPTIONS})
BY_AGENT = MappingProxyType({entry.agent: entry for entry in SUBSCRIPTIONS})
