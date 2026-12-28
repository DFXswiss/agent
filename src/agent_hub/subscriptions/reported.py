"""Which record kind a `quota` item is about, by provider (ADR-3383, point 2).

Every provider of the registry (`agent_hub.subscription_kinds`) has one entry in `REPORTS`, so whoever needs the
difference asks for a value here and never for a kind: `kind_of(family)` is the record kind of an item, by the `family`
it names. Every reading is kept with its record (`hub.subscription_quota`), whatever its provider and its uses.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTIONS


@dataclass(frozen=True)
class Report:
    """What the `quota` items of one provider look like."""

    names_family: bool
    """The items name the provider's `family`; the items of one provider alone name none."""


REPORTS = {"claude": Report(names_family=False), "openai": Report(names_family=True)}
UNNAMED_KIND = next(entry.kind for entry in SUBSCRIPTIONS if not REPORTS[entry.family].names_family)


def kind_of(family: str | None) -> str:
    """The record kind of an item (module docstring)."""
    return UNNAMED_KIND if family is None else BY_FAMILY[family].kind
