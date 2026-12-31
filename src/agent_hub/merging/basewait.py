"""Whether a merge request waits for something another part of the hub ends (ADR-1660 section 4, "The base is taken
in"): a push or a conflict order on its branch, or the place of another base merge.

The executor says so when it puts such a request back (`waits`). Whatever may end the wait says `moved` after its
commit: the end of an operation or of a conflict order (`agent_hub.merging.signals`), an event of a pull request
(`agent_hub.pulls.told`), new facts of a head (`agent_hub.automerge.hubfacts`) and the executor itself where it frees a
place. Only while a request waited within `KEPT_SECONDS` does that begin the executor's next pass now; otherwise it
costs a comparison in memory, no statement and no pass. It decides nothing: what is due is read from the database, and
what a restart forgets is found by the executor's own interval."""

from __future__ import annotations

import time

from agent_hub.jobs import wake

EXECUTE_JOB = "merging.execute"
"""The job of the merge executor (`merging.jobs`), woken by whoever gave it something to do (`agent_hub.jobs.wake`)."""
KEPT_SECONDS = 1800.0
"""As long as such a wait lasts at most (`basetake.HELD_SECONDS`)."""
_monotonic = time.monotonic
"""The clock (a test replaces it)."""
_until: list[float] = [0.0]


def waits() -> None:
    """A request waits now."""
    _until[0] = _monotonic() + KEPT_SECONDS


def clear() -> None:
    """No request waits (a test's start)."""
    _until[0] = 0.0


def moved() -> bool:
    """Something ended that a request may wait for; whether a pass begins for it."""
    return _monotonic() < _until[0] and wake(EXECUTE_JOB)
