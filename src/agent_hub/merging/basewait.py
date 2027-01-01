"""Whether a merge request waits for something another part of the hub ends (ADR-1660 section 4, "The base is taken
in"): a push or a conflict order on its branch, the place of another base merge, a new head or a read of the base.

The executor says so when it puts such a request back (`waits`). Whatever may end the wait says `moved` after its
commit: the end of an operation or of a conflict order (`agent_hub.merging.signals`), an event of a pull request
(`agent_hub.pulls.told`), new facts of a head (`agent_hub.automerge.hubfacts`) and the executor itself where it frees a
place. Only while a request waits does that begin the executor's next pass now; otherwise it costs a comparison in
memory, no statement and no pass. It decides nothing: what is due is read from the database.

While a request waits, each pass of the executor asks the database whether one still does (`asks`, `learn`), and only
then for waits that ran out while a freeze or a missing writer keeps it from claiming them (`executor._settle_overdue`).
So both end with the last wait. A new process does not know what waits: its first pass asks, and for `OVERLAP_SECONDS`
one pass every `REPEAT_SECONDS` asks again, since during a deploy the process before it may still put a request back.
After that no pass asks until this process puts a request back itself."""

from __future__ import annotations

import time

from agent_hub.jobs import wake

EXECUTE_JOB = "merging.execute"
"""The job of the merge executor (`merging.jobs`), woken by whoever gave it something to do (`agent_hub.jobs.wake`)."""
KEPT_SECONDS = 1800.0
"""As long as such a wait lasts at most (`basetake.HELD_SECONDS`): without a pass meanwhile it is taken for over."""
OVERLAP_SECONDS = 600.0
"""How long after its first pass a process asks for the waits of the one before it, far longer than a deploy lets both
run."""
REPEAT_SECONDS = 60.0
"""The time between two of these questions."""
_NEVER = float("-inf")
_monotonic = time.monotonic
"""The clock (a test replaces it)."""
_until: list[float] = [0.0]
_began: list[float | None] = [None]
"""When this process asked first, None before."""
_asked: list[float] = [_NEVER]


def waits() -> None:
    """A request waits now."""
    _until[0] = _monotonic() + KEPT_SECONDS


def asks() -> bool:
    """Whether this pass asks the database if a request waits (module docstring)."""
    began, now = _began[0], _monotonic()
    if _until[0] > 0.0 or began is None:
        return True
    return now - began <= OVERLAP_SECONDS and now - _asked[0] >= REPEAT_SECONDS


def learn(waiting: bool) -> None:
    """What the database answered."""
    _asked[0] = _monotonic()
    if _began[0] is None:
        _began[0] = _asked[0]
    _until[0] = _asked[0] + KEPT_SECONDS if waiting else 0.0


def clear() -> None:
    """No request waits, and no process before this one runs (a test's start)."""
    _until[0], _began[0], _asked[0] = 0.0, _NEVER, _NEVER


def forget() -> None:
    """A process begins (a test's restart)."""
    _until[0], _began[0], _asked[0] = 0.0, None, _NEVER


def moved() -> bool:
    """Something ended that a request may wait for; whether a pass begins for it."""
    return _monotonic() < _until[0] and wake(EXECUTE_JOB)
