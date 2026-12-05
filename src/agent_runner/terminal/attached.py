"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-56, ADR-544).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension of the prompt delivery
(`prompts.deliver.Deliverer.suspend_idle`, `pause`) leaves such a session alone: a person who reads or thinks in front
of Claude Code is not idle, and a suspension would end the pane under the person's eyes.

The release decision of a move (`prompts.release`, ADR-631 section 3 step 2) keeps a record of its own: it compares
the number of attaches of a session (`attaches`, never emptied) with the number when it read the request, so it never
consumes `SEEN`, which `touched` empties for the idle suspension. The count of a session goes when the session ended
(`forget`, called by the idle suspension's round, which reads the live main sessions anyway).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

COUNTS: Counter[str] = Counter()
SEEN: set[str] = set()
"""Sessions a terminal attached to since the idle suspension last looked (`touched`): an attach that begins and ends
between two of its rounds still restarts the session's idle time."""
ATTACHES: Counter[str] = Counter()
"""Every attach per session since the daemon started (`attaches`)."""


@contextmanager
def held(session_id: str) -> Iterator[None]:
    """Count the session as attached while the block runs."""
    COUNTS[session_id] += 1
    ATTACHES[session_id] += 1
    SEEN.add(session_id)
    try:
        yield
    finally:
        COUNTS[session_id] -= 1
        if COUNTS[session_id] <= 0:
            del COUNTS[session_id]


def sessions() -> frozenset[str]:
    """The sessions with at least one attached terminal."""
    return frozenset(COUNTS)


def touched() -> frozenset[str]:
    """The sessions attached now or since the last call (`SEEN`, emptied here)."""
    found = frozenset(SEEN) | frozenset(COUNTS)
    SEEN.clear()
    return found


def attaches(session_id: str) -> int:
    """How often a terminal attached to the session since the daemon started (read only: nothing is emptied)."""
    return ATTACHES[session_id]


def counted() -> frozenset[str]:
    """The sessions with an attach count (`ATTACHES`)."""
    return frozenset(ATTACHES)


def forget(session_ids: Iterable[str]) -> None:
    """These sessions ended: their attach counts go (`prompts.deliver.Deliverer.suspend_idle`, every round), unless a
    terminal is still attached (its count goes in a later round)."""
    for session_id in session_ids:
        if session_id not in COUNTS:
            ATTACHES.pop(session_id, None)
