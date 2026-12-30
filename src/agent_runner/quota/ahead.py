"""A login that was just stored is read ahead of everything the quota round only repeats (05-runner.md section 10.6).

The pollers of the task `quota` read one record after the other, so a new login waited for every slow read before it.
`only_new(context)` is True from the notice of a login (`quota.after_login.soon`) to the end of the round that reads it:
until then the pollers of both programs pass over every login they have read already, and no renewal begins that is only
due (one after a `401` does). Their times stay as they are, so the next regular round makes up for them
(`quota.tasks.TICK_S`). A new login therefore waits for at most the one read or renewal that is under way.

Notices that follow each other without a pause cannot hold the other logins up for good: after `MOST_ROUNDS` rounds in a
row that passed something over, the next one (`begin_round`, `end_round`) first makes one read or renewal that is due
(`takes`) and only then passes over the others again. The round after it passes over everything, so a login noticed
during that one read is the next to be read; one whose own round makes up waits for that one read as well. The rounds
that make up take turns: none makes a read or renewal a second time before each other one that is due had its turn, so
a renewal that fails again and again holds no other login up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ATTRIBUTE = "quota_after_login"
MOST_ROUNDS = 2
"""The round a notice interrupts and the one that reads the new login."""


@dataclass
class Pass:
    """The owners whose round has not begun yet, and whether the task that serves them runs (one per daemon)."""

    waiting: set[str] = field(default_factory=set)
    running: bool = False
    reading: bool = False
    """The round that reads the owners that waited is under way."""
    whole: bool = False
    """The round under way makes one read or renewal that is due, whatever waits."""
    made: bool = False
    """The round under way made it."""
    served: set[str] = field(default_factory=set)
    """What had its turn in the rounds that made up, since each other one that was due had one."""
    passed: bool = False
    """The round under way passed something over."""
    rounds: int = 0
    """The rounds in a row that did."""


def of(context: Any) -> Pass:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Pass):
        return found
    created = Pass()
    setattr(context, ATTRIBUTE, created)
    return created


def only_new(context: Any) -> bool:
    """A new login waits for its first reading or gets it now (module docstring); never without the task that serves
    it, so nothing is passed over for a login nobody reads. False as well while the round under way still has the one
    read or renewal to make that makes up for the ones before it: `takes` decides which."""
    found = of(context)
    if not (found.running and (found.reading or found.waiting)) or (found.whole and not found.made):
        return False
    found.passed = True
    return True


def takes(context: Any, name: str) -> bool:
    """Whether the read of a login that was read before, or the renewal that is only due, is made now (module
    docstring). `name` names it; asked directly before it is made, when nothing else holds it back."""
    found = of(context)
    waits = found.running and bool(found.reading or found.waiting)
    if waits and (not found.whole or found.made or name in found.served):
        found.passed = True
        return False
    found.made = True
    if found.whole:
        found.served.add(name)
    return True


def begin_round(context: Any) -> None:
    """A round of the task `quota` begins (module docstring)."""
    found = of(context)
    found.whole, found.passed, found.made = found.rounds >= MOST_ROUNDS, False, False


def end_round(context: Any, *, done: bool) -> None:
    """The round ended; one that failed (not `done`) and passed nothing over makes up for nothing, but its one read or
    renewal counts, so a login noticed meanwhile goes first in the next round."""
    found = of(context)
    if found.whole and found.made and (found.passed or not done):
        found.rounds = 1
    elif found.passed:
        if found.whole:
            found.served.clear()  # each one that is due had its turn: the next round begins again
        found.rounds += 1
    elif done:
        found.rounds = 0
        found.served.clear()
    found.whole = False
