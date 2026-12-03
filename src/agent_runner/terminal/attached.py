"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-54, ADR-544).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension of the prompt delivery
(`prompts.deliver.Deliverer.suspend_idle`, `pause`) leaves such a session alone: a person who reads or thinks in front
of Claude Code is not idle, and a suspension would end the pane under the person's eyes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

COUNTS: Counter[str] = Counter()


@contextmanager
def held(session_id: str) -> Iterator[None]:
    """Count the session as attached while the block runs."""
    COUNTS[session_id] += 1
    try:
        yield
    finally:
        COUNTS[session_id] -= 1
        if COUNTS[session_id] <= 0:
            del COUNTS[session_id]


def sessions() -> frozenset[str]:
    """The sessions with at least one attached terminal."""
    return frozenset(COUNTS)
