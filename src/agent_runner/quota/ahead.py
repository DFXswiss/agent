"""A login that was just stored is read ahead of everything the quota round only repeats (05-runner.md section 10.6).

The pollers of the task `quota` read one record after the other, so a new login waited for every slow read before it.
`only_new(context)` is True from the notice of a login (`quota.after_login.soon`) to the end of the round that reads it:
until then the pollers of both programs pass over every login they have read already, and no renewal begins that is only
due (one after a `401` does). Their times stay as they are, so the next regular round makes up for them
(`quota.tasks.TICK_S`). A new login therefore waits for at most the one read or renewal that is under way.

Notices that follow each other without a pause cannot hold the other logins up for good: after `MOST_ROUNDS` rounds in a
row that passed something over, counted from the last one that also made something, the next one (`begin_round`,
`end_round`) makes the read or renewal that waited longest (`takes`). It passes over the others that ask before it, and
those after it while a new login waits. It makes none when that one is no longer due; then a later round makes up.
The round after one that made something makes none of them, so a login noticed during that one read is the next to be
read; one whose own round makes up waits for that one read as well.

What is due stands in a queue (`Pass.queue`), filled by the round before the one that makes up and by that one, and the
one that waits longest goes first, also when no new login waits as the round begins: neither a renewal that fails again
and again nor logins that become due anew hold another one up. What a round that asked for everything no longer finds
due leaves the queue. A login this device wrote with a renewal of its own (`stored`) is no new one: its read is due like
that of a login read before. The signature tells it from one stored under the same ID and version after the record was
removed, which is read at once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials.subscriptions import Login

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
    lists: bool = False
    """The round under way finds out what is due (`queue`), until it `made` something."""
    made: bool = False
    """The round under way made a read or renewal that is due."""
    queue: list[str] = field(default_factory=list)
    """What is due and was passed over, the longest waiting first."""
    asked: set[str] = field(default_factory=set)
    """What the round under way found due."""
    renewed: dict[str, frozenset[Login]] = field(default_factory=dict)
    """Record ID -> the logins this device sent with its last renewal, one per try of its write, and those of the
    version this one replaces, which the record holds until a try succeeds."""
    passed: bool = False
    """The round under way passed something over."""
    rounds: int = 0
    """The rounds in a row that did, counted from the last one that also made something."""


def of(context: Any) -> Pass:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Pass):
        return found
    created = Pass()
    setattr(context, ATTRIBUTE, created)
    return created


def _waits(found: Pass) -> bool:
    """A new login waits for its first reading or gets it now; never without the task that serves it, so nothing is
    passed over for a login nobody reads."""
    return found.running and bool(found.reading or found.waiting)


def only_new(context: Any) -> bool:
    """Everything but a new login is passed over (module docstring). False as well while the round under way still
    finds out what is due: then `takes` decides about each read and renewal."""
    found = of(context)
    if not _waits(found) or (found.lists and not found.made):
        return False
    found.passed = True
    return True


def takes(context: Any, name: str) -> bool:
    """Whether the read of a login that is no new one, or the renewal that is only due, is made now (module docstring).
    `name` names it; asked directly before it is made, when nothing else holds it back."""
    found = of(context)
    found.asked.add(name)
    first = not found.queue or found.queue[0] == name
    makes_up = found.whole and not found.made  # the queue decides, also when no new login waits yet
    if (not first) if makes_up else _waits(found):
        if name not in found.queue:
            found.queue.append(name)
        found.passed = True
        return False
    found.made = True
    if name in found.queue:
        found.queue.remove(name)
    return True


def stored(context: Any, login: Login) -> None:
    """This device writes `login` with a renewal. Said before each try, since its answer may be lost: every one seals
    the login anew, and the hub may hold that of any try."""
    known = of(context).renewed
    tries = {tried for tried in known.get(login[0], ()) if login[1] - 1 <= tried[1] <= login[1]}
    known[login[0]] = frozenset({*tries, login})


def renewed(context: Any, login: Login) -> bool:
    """`login` is one this device renewed, not a new one."""
    return login in of(context).renewed.get(login[0], ())


def begin_round(context: Any) -> None:
    """A round of the task `quota` begins (module docstring)."""
    found = of(context)
    found.whole, found.lists = found.rounds >= MOST_ROUNDS, found.rounds >= MOST_ROUNDS - 1
    found.passed = found.made = False
    found.asked.clear()


def end_round(context: Any, *, done: bool) -> None:
    """The round ended. After one that made a read or renewal and passed something over, whichever round it was, a login
    noticed meanwhile goes first in the next one. One that failed (not `done`) and passed nothing over makes up for
    nothing, but its one read or renewal counts. When it made nothing because what waited longest did not ask, that goes
    to the end of the queue: it may be due no more, and rounds that keep failing would wait for it."""
    found = of(context)
    if found.made and (found.passed or (found.whole and not done)):
        found.rounds = 1
    elif found.passed:
        if found.lists and done:  # it asked for everything that is due
            found.queue = [name for name in found.queue if name in found.asked]
        elif found.whole and found.queue[0] not in found.asked:
            found.queue.append(found.queue.pop(0))
        found.rounds += 1
    elif done:
        found.rounds = 0
        found.queue.clear()
    found.whole = found.lists = False
