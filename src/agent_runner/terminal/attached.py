"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-56, ADR-544).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension leaves such a session
alone: a person who reads or thinks in front of Claude Code is not idle, and a suspension would end the pane under the
person's eyes. Two parts of the runner suspend idle sessions, and each asks on its own (`touched`): the prompt delivery
for main sessions (`prompts.deliver.Deliverer.suspend_idle`, `pause`) and the subagent controller for subagent sessions
(`subagents.controller.Subagents.tick`, `subagents.turns.Turns`; every session can be attached since the change of
2026-12-04 of E-56).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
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


@contextmanager
def held(session_id: str) -> Iterator[None]:
    """Count the session as attached while the block runs."""
    COUNTS[session_id] += 1
    for seen in SEEN.values():
        seen.add(session_id)
    try:
        yield
    finally:
        COUNTS[session_id] -= 1
        if COUNTS[session_id] <= 0:
            del COUNTS[session_id]


def sessions() -> frozenset[str]:
    """The sessions with at least one attached terminal."""
    return frozenset(COUNTS)


def touched(consumer: str) -> frozenset[str]:
    """The sessions attached now or since `consumer` last called (its `SEEN` set, emptied here)."""
    seen = SEEN[consumer]
    found = frozenset(seen) | frozenset(COUNTS)
    seen.clear()
    return found


def clear() -> None:
    """Forget every connection and every consumer's view (tests)."""
    COUNTS.clear()
    for seen in SEEN.values():
        seen.clear()
