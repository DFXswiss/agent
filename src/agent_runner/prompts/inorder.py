"""Notices of one sender for one session, handed over one right after the other (ADR-5761).

The rounds of the conflict watch run side by side (`github.watch.PARALLEL`), so several may have a notice for the same
session at once. Each hand-over takes the session's delivery lock, and a round that finds it taken leaves its notice to
a later round; so of several notices of one moment only the first went out, and each of the others began a turn of its
own later. `hand` lets them follow one another instead: together they reach the guest within one turn of the session,
and the guest hands them over as one (`agent_guest.bundles`).

Nothing waits longer than the hand-overs before it take, and nobody waits behind them: a hand-over still gives way to a
person's prompt by its own checks (`github.watch._hand_now`). Once a hand-over does not go through - a person's prompt
waits, a pause holds the session, its guest does not answer -, those queued behind it at that moment are left to a later
round at once, as all but the first were before, so a guest that is away costs one timeout and not one per notice.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

ATTRIBUTE = "notices_in_order"


@dataclass
class _Line:
    """The hand-overs of one session that run or wait."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    missed: int = 0
    """How many did not go through since the line began."""


async def hand(holder: Any, session_id: str, work: Callable[[], Awaitable[bool]]) -> bool:
    """`work()` once the hand-overs of the session before it are done; False without it when one of them did not go
    through (module docstring). `holder` keeps the lines: one object per sender and daemon."""
    lines: dict[str, _Line] = getattr(holder, ATTRIBUTE, None) or {}
    setattr(holder, ATTRIBUTE, lines)
    line = lines.setdefault(session_id, _Line())
    missed = line.missed
    line.users += 1
    try:
        async with line.lock:
            if line.missed != missed:
                return False
            done = False
            try:
                done = await work()
            finally:
                line.missed += not done
            return done
    finally:
        line.users -= 1
        if not line.users:
            del lines[session_id]
