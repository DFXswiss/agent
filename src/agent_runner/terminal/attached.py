"""The sessions a person's terminal is attached to right now, in this daemon (KONZEPT E-56, ADR-544), and the people
attached to write (KONZEPT E-63, ADR-636).

`agent_runner.terminal.requests` counts each connection while it is joined; the idle suspension of the prompt delivery
(`prompts.deliver.Deliverer.suspend_idle`, `pause`) leaves such a session alone: a person who reads or thinks in front
of Claude Code is not idle, and a suspension would end the pane under the person's eyes.

**Writers** (`writing`, `writer`): a connection the hub paired with `write` access - the person's verified device
request (`flow.user`, the person also for a request of the person's agent) and the hub's own check of `task:write`
(`terminal.connect`, rechecked every minute) - is counted for that person while its `sshd` runs. Only such a
connection can type into the pane (a reader's `tmux attach -r` takes no keys), so a turn of typed text was typed by one
of the writers of the session. `writer(session_id)` names the one person who is attached to write now or left within
`GRACE_SECONDS` (the guest's journal reaches the runner a moment after the keys: a person who presses Enter and closes
the window at once still typed that turn); None when nobody or more than one person is: then nobody can be named, and
the audit names nobody for the typed turn (`credentials.acting`), as for prompts of two people in one turn. The name
is attribution only: what the turn may do follows from the task (KONZEPT E-63). The counts live in the daemon like the
connections themselves: a restart of the daemon ends every connection.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager

COUNTS: Counter[str] = Counter()
SEEN: set[str] = set()
"""Sessions a terminal attached to since the idle suspension last looked (`touched`): an attach that begins and ends
between two of its rounds still restarts the session's idle time."""
WRITERS: dict[str, Counter[str]] = {}
"""Per session: the people attached to write now, with their number of connections."""
LEFT: dict[str, dict[str, float]] = {}
"""Per session: when each writer's last connection ended (`CLOCK`)."""
GRACE_SECONDS = 120.0
"""How long a writer who left still counts for a typed turn (module docstring)."""
CLOCK: Callable[[], float] = time.monotonic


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


def touched() -> frozenset[str]:
    """The sessions attached now or since the last call (`SEEN`, emptied here)."""
    found = frozenset(SEEN) | frozenset(COUNTS)
    SEEN.clear()
    return found
