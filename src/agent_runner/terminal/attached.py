"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-56, ADR-544), and the people
attached to write (KONZEPT E-72, ADR-636).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension leaves such a session
alone: a person who reads or thinks in front of Claude Code is not idle, and a suspension would end the pane under the
person's eyes. Two parts of the runner suspend idle sessions, and each asks on its own (`touched`): the prompt delivery
for main sessions (`prompts.deliver.Deliverer.suspend_idle`, `pause`) and the subagent controller for subagent sessions
(`subagents.controller.Subagents.tick`, `subagents.turns.Turns`; every session can be attached since the change of
2026-12-04 of E-56).

**Writers** (`writing`, `writer`): a connection the hub paired with `write` access - the person's verified device
request (`flow.user`, the person also for a request of the person's agent) and the hub's own check of `task:write`
(`terminal.connect`, rechecked every minute) - is counted for that person while its `sshd` runs. Only such a
connection can type into the pane (a reader's `tmux attach -r` takes no keys), so a turn of typed text was typed by one
of the writers of the session. `writer(session_id)` names the one person who is attached to write now or left within
`GRACE_SECONDS` (the guest's journal reaches the runner a moment after the keys: a person who presses Enter and closes
the window at once still typed that turn); None when nobody or more than one person is: then nobody can be named, and
the audit names nobody for the typed turn (`credentials.acting`), as for prompts of two people in one turn. The name
is attribution only: what the turn may do follows from the task (KONZEPT E-72). The counts live in the daemon like the
connections themselves: a restart of the daemon ends every connection.

The release decision of a move (`prompts.release`, ADR-631 section 3 step 2) keeps a record of its own: it compares
the number of attaches of a session (`attaches`, never emptied) with the number when it read the request, so it never
consumes `SEEN`, which `touched` empties for the idle suspensions. The count of a session goes when the session ended
(`forget`, called by the prompt delivery's idle round, which reads the live main sessions anyway).

The report of the sessions at rest (`contexts.rest`, ADR-4681) reads here only who is attached now (`sessions`). That
one was attached is in the store (`contexts.store.terminal_attached`), because no restart may forget it.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

DELIVERY = "delivery"
"""The idle suspension of main sessions (`prompts.deliver`)."""
SUBAGENTS = "subagents"
"""The idle suspension of subagent sessions (`subagents.controller`)."""
CONSUMERS = (DELIVERY, SUBAGENTS)

COUNTS: Counter[str] = Counter()
SEEN: dict[str, set[str]] = {consumer: set() for consumer in CONSUMERS}
"""Per consumer, the sessions a terminal attached to since it last looked (`touched`): an attach that begins and ends
between two of its rounds still restarts the session's idle time. Each consumer has its own set, so one that looks
never takes an attach away from the other."""
WRITERS: dict[str, Counter[str]] = {}
"""Per session: the people attached to write now, with their number of connections."""
LEFT: dict[str, dict[str, float]] = {}
"""Per session: when each writer's last connection ended (`CLOCK`)."""
GRACE_SECONDS = 120.0
"""How long a writer who left still counts for a typed turn (module docstring)."""
CLOCK: Callable[[], float] = time.monotonic
ATTACHES: Counter[str] = Counter()
"""Every attach per session since the daemon started (`attaches`)."""


@contextmanager
def held(session_id: str) -> Iterator[None]:
    """Count the session as attached while the block runs."""
    COUNTS[session_id] += 1
    ATTACHES[session_id] += 1
    for seen in SEEN.values():
        seen.add(session_id)
    try:
        yield
    finally:
        COUNTS[session_id] -= 1
        if COUNTS[session_id] <= 0:
            del COUNTS[session_id]


@contextmanager
def writing(session_id: str, user: str) -> Iterator[None]:
    """Count `user` as attached to write into the session's pane while the block runs (module docstring)."""
    WRITERS.setdefault(session_id, Counter())[user] += 1
    try:
        yield
    finally:
        found = WRITERS[session_id]
        found[user] -= 1
        if found[user] <= 0:
            del found[user]
            LEFT.setdefault(session_id, {})[user] = CLOCK()
        if not found:
            del WRITERS[session_id]


def writer(session_id: str) -> str | None:
    """The one person attached to write into the session's pane now or within `GRACE_SECONDS`; None otherwise."""
    now = CLOCK()
    left = LEFT.get(session_id, {})
    for user, at in list(left.items()):
        if now - at > GRACE_SECONDS:
            del left[user]
    if not left:
        LEFT.pop(session_id, None)
    found = set(WRITERS.get(session_id, ())) | set(left)
    return next(iter(found)) if len(found) == 1 else None


def sessions() -> frozenset[str]:
    """The sessions with at least one attached terminal."""
    return frozenset(COUNTS)


def touched(consumer: str) -> frozenset[str]:
    """The sessions attached now or since `consumer` last called (its `SEEN` set, emptied here)."""
    seen = SEEN[consumer]
    found = frozenset(seen) | frozenset(COUNTS)
    seen.clear()
    return found


def attaches(session_id: str) -> int:
    """How often a terminal attached to the session since the daemon started (read only: nothing is emptied)."""
    return ATTACHES[session_id]


def counted() -> frozenset[str]:
    """The sessions with an attach count (`ATTACHES`)."""
    return frozenset(ATTACHES)


def forget(session_ids: Iterable[str]) -> None:
    """These sessions ended: their attach counts go (`prompts.deliver.Deliverer.suspend_idle`, every round), unless a
    terminal is still attached (its count goes in a later round), and so do the writers who left them, unless one
    still writes (`LEFT`, otherwise emptied only by `writer`, which an ended session never calls)."""
    for session_id in session_ids:
        if session_id not in COUNTS:
            ATTACHES.pop(session_id, None)
        if session_id not in WRITERS:
            LEFT.pop(session_id, None)


def clear() -> None:
    """Forget every connection, every consumer's view, every writer and every attach count (tests)."""
    COUNTS.clear()
    for seen in SEEN.values():
        seen.clear()
    WRITERS.clear()
    LEFT.clear()
    ATTACHES.clear()
