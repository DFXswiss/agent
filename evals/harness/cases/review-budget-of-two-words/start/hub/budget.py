"""The budget of a key at the provider, as the hub shows it."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Word:
    """What one device read from one answer of the provider."""

    device: str
    at: float
    limit: int
    remaining: int
    resets_at: float


def view(words: Iterable[Word], now: float) -> tuple[int, int] | None:
    """`(limit, remaining)` of the current window, None without a word of it."""
    current = [word for word in words if word.resets_at > now]
    if not current:
        return None
    limit = max(word.limit for word in current)
    remaining = min(word.remaining for word in current)
    return limit, remaining
