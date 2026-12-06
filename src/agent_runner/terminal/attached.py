"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-56, ADR-544).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension of the prompt delivery
(`prompts.deliver.Deliverer.suspend_idle`, `pause`) leaves such a session alone: a person who reads or thinks in front
of Claude Code is not idle, and a suspension would end the pane under the person's eyes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

COUNTS: Counter[str] = Counter()
SEEN: set[str] = set()
"""Sessions a terminal attached to since the idle suspension last looked (`touched`): an attach that begins and ends
between two of its rounds still restarts the session's idle time."""


@contextmanager
def held(session_id: str) -> Iterator[None]:
    """Count the session as attached while the block runs."""
    COUNTS[session_id] += 1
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
