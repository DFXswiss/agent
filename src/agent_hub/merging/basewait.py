"""Whether a merge request waits for something another part of the hub ends (ADR-1660 section 4, "The base is taken
in"): a push or a conflict order on its branch, the place of another base merge, a new head or a read of the base.

The executor says so when it puts such a request back (`waits`). Whatever may end the wait says `moved` after its
commit: the end of an operation or of a conflict order (`agent_hub.merging.signals`), an event of a pull request
(`agent_hub.pulls.told`), new facts of a head (`agent_hub.automerge.hubfacts`) and the executor itself where it frees a
place. Only while a request waited within `KEPT_SECONDS` does that begin the executor's next pass now; otherwise it
costs a comparison in memory, no statement and no pass. It decides nothing: what is due is read from the database.

The executor also looks for waits that ran out while a freeze or a missing writer keeps it from claiming them
(`executor._settle_overdue`), only while `overdue` says that one may have. A new process does not know what waits: its
first pass asks the database once (`known`, `learn`), so a restart forgets no wait."""

from __future__ import annotations

import time

from agent_hub.jobs import wake

EXECUTE_JOB = "merging.execute"
"""The job of the merge executor (`merging.jobs`), woken by whoever gave it something to do (`agent_hub.jobs.wake`)."""
KEPT_SECONDS = 1800.0
"""As long as such a wait lasts at most (`basetake.HELD_SECONDS`)."""
LATE_SECONDS = 600.0
"""How much longer the executor looks for a wait that ran out (`overdue`): several passes after its end."""
_monotonic = time.monotonic
"""The clock (a test replaces it)."""
_until: list[float] = [0.0]
_known: list[bool] = [False]


def waits() -> None:
    """A request waits now."""
    _until[0] = _monotonic() + KEPT_SECONDS


def known() -> bool:
    """Whether this process knows if a request waited before it began."""
    return _known[0]


def learn(waiting: bool) -> None:
    """What the database says about the requests of an earlier process."""
    _known[0] = True
    if waiting:
        waits()


def clear() -> None:
    """No request waits (a test's start)."""
    _until[0], _known[0] = 0.0, True


def forget() -> None:
    """A process begins (a test's restart)."""
    _until[0], _known[0] = 0.0, False


def moved() -> bool:
    """Something ended that a request may wait for; whether a pass begins for it."""
    return _monotonic() < _until[0] and wake(EXECUTE_JOB)


def overdue() -> bool:
    """Whether a request may wait longer than it should (`KEPT_SECONDS` after it was last put back)."""
    return _until[0] > 0.0 and _monotonic() < _until[0] + LATE_SECONDS
