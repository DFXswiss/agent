"""A login that was just stored is read ahead of everything the quota round only repeats (05-runner.md section 10.6).

The pollers of the task `quota` read one record after the other, so a new login waited for every slow read before it.
`only_new(context)` is True from the notice of a login (`quota.after_login.soon`) to the end of the round that reads it:
until then the pollers of both programs pass over every login they have read already, and no renewal begins that is only
due (one after a `401` does). Their times stay as they are, so the next regular round makes up for them
(`quota.tasks.TICK_S`). A new login therefore waits for at most the one read or renewal that is under way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ATTRIBUTE = "quota_after_login"


@dataclass
class Pass:
    """The owners whose round has not begun yet, and whether the task that serves them runs (one per daemon)."""

    waiting: set[str] = field(default_factory=set)
    running: bool = False
    reading: bool = False
    """The round that reads the owners that waited is under way."""


def of(context: Any) -> Pass:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Pass):
        return found
    created = Pass()
    setattr(context, ATTRIBUTE, created)
    return created


def only_new(context: Any) -> bool:
    """A new login waits for its first reading or gets it now (module docstring); never without the task that serves
    it, so nothing is passed over for a login nobody reads."""
    found = of(context)
    return found.running and (found.reading or bool(found.waiting))
