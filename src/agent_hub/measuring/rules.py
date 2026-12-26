"""The states of a measuring run and of its jobs (ADR-2852), decided without a database.

A **run** goes `listing` (one VM reads the two lists at the commit), `measuring` (one VM per test run, one per batch of
endpoints), `entering` (one VM enters the results with the repository's own scripts), `publishing` (the hub writes the
commit and the pull request) and ends `done`, `failed` or `stopped`.

A **job** is one VM. A job whose VM the platform lost - no VM, a VM that went away, a set-up that failed - gave no
result and is placed once more; the second loss leaves it `unfinished`, and its rows without a report stay as they were.
A red test run and an endpoint over 100 ms are results: they are never repeated.
"""

from __future__ import annotations

from collections.abc import Iterable

LISTING, MEASURING, ENTERING, PUBLISHING = "listing", "measuring", "entering", "publishing"
DONE, FAILED, STOPPED = "done", "failed", "stopped"
WAITING, PLACED, UNFINISHED = "waiting", "placed", "unfinished"
"""The states of a job, with `DONE`."""
LIST, TEST, TIME, ENTER = "list", "test", "time", "enter"
MAX_ATTEMPTS = 2
NOTHING_MEASURED = "nothing_measured"
"""The reason of a run without a single result: it opens no pull request."""


def after_loss(attempts: int) -> str:
    """The state of a job whose VM the platform lost in its placement number `attempts`."""
    return WAITING if attempts < MAX_ATTEMPTS else UNFINISHED


def following(state: str, jobs: Iterable[tuple[str, str]], measured: bool) -> tuple[str, str | None]:
    """The state of a run after its jobs `(kind, state)` changed, and the reason of a run that failed. `measured` says
    whether any of its rows has a report. A run whose results cannot be entered fails; one with unfinished rows goes
    on, because they are named in its pull request."""
    states = list(jobs)
    working = any(job in (WAITING, PLACED) for _kind, job in states)
    ended = {kind: job for kind, job in states if kind in (LIST, ENTER)}
    if state == LISTING and ended.get(LIST) == DONE:  # the jobs it named wait already
        return (MEASURING, None) if working else (FAILED, NOTHING_MEASURED)
    if working:
        return state, None
    if state == LISTING:
        return FAILED, "list_unfinished"
    if state == MEASURING:
        return (ENTERING, None) if measured else (FAILED, NOTHING_MEASURED)
    if state == ENTERING:
        return (PUBLISHING, None) if ended.get(ENTER) == DONE else (FAILED, "enter_unfinished")
    return state, None
