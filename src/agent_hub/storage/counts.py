"""What a storage pass removed: a count and the sealed bytes (HOT-37, ADR-111)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Pruned:
    """Objects (or rows) and sealed bytes removed."""

    events: int = 0
    bytes: int = 0

    def __add__(self, other: Pruned) -> Pruned:
        return Pruned(self.events + other.events, self.bytes + other.bytes)
