"""How the reading of a subscription reaches the hub and where it is kept, by provider (ADR-3383, point 2).

Every provider of the registry (`agent_hub.subscription_kinds`) has one entry in `REPORTS`, so whoever needs the
difference asks for a value here and never for a kind:

- `kind_of(family)`: the record kind a `quota` item is about, by the `family` it names.
- `KEPT_BY_OWNER`: SQL over a record `c`: its newest reading is kept by its owner (`hub.quota_snapshot`,
  `hub.quota_unreadable`); that of every other record is kept with the record (`hub.subscription_quota`).
- `by_owner(kind, primary)`: the same of a record that was read.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTIONS


@dataclass(frozen=True)
class Report:
    """What the `quota` items of one provider look like."""

    names_family: bool
    """The items name the provider's `family`, and each reading is kept with its record. Else they name none, and the
    reading of a person's own primary record is kept by its owner; the items of one provider alone may do so."""


REPORTS = {"claude": Report(names_family=False), "openai": Report(names_family=True)}
OWNER_KINDS = tuple(entry.kind for entry in SUBSCRIPTIONS if not REPORTS[entry.family].names_family)
KEPT_BY_OWNER = f"c.is_primary AND c.kind IN ({', '.join(repr(kind) for kind in OWNER_KINDS)})"


def kind_of(family: str | None) -> str:
    """The record kind of an item (module docstring)."""
    return OWNER_KINDS[0] if family is None else BY_FAMILY[family].kind


def by_owner(kind: str, primary: bool) -> bool:
    """Whether the reading of a record is kept by its owner (module docstring)."""
    return primary and kind in OWNER_KINDS
