"""The ages a list can be bounded to."""

from __future__ import annotations

from datetime import datetime, timedelta

AGES = {"24h": timedelta(hours=24), "3d": timedelta(days=3), "7d": timedelta(days=7)}


def within(opened: datetime, age: str, now: datetime) -> bool:
    """Whether something opened at `opened` is at most `age` old; exactly that old still counts."""
    return now - opened <= AGES[age]
