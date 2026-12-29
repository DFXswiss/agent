"""How the reading of a subscription reaches the hub, by provider (ADR-3383, point 2).

Every provider of the registry (`agent_hub.subscription_kinds`) has one entry in `REPORTS`, so whoever needs the
difference asks for a value here and never for a kind:

- `kind_of(family)`: the record kind a `quota` item is about, by the `family` it names.

Where a reading is kept is no difference: every one is kept with its record (`hub.subscription_quota`), of either
provider and whether or not it is the record a form without an ID means (ADR-1892 section 6g).
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTIONS


@dataclass(frozen=True)
class Report:
    """What the `quota` items of one provider look like."""

    names_family: bool
    """The items name the provider's `family`; the items of one provider alone may name none."""


REPORTS = {"claude": Report(names_family=False), "openai": Report(names_family=True)}
UNNAMED = next(entry.kind for entry in SUBSCRIPTIONS if not REPORTS[entry.family].names_family)
"""The record kind of an item that names no family."""


def kind_of(family: str | None) -> str:
    """The record kind of an item (module docstring)."""
    return UNNAMED if family is None else BY_FAMILY[family].kind
