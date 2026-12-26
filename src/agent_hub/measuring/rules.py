"""The states of a measuring run and of its jobs (ADR-2852), decided without a database.

A **run** goes `listing` (the hub plans its VMs from the two lists it holds), `measuring` (one VM per test run, one per
batch of endpoints), `entering` (one VM enters the results with the repository's own scripts), `publishing` (the hub
writes the commit and the pull request) and ends `done`, `failed` or `stopped`.

A **job** is one VM. A job whose VM the platform lost - no VM, a VM that went away, a set-up that failed - with rows
that have no result is placed once more for those; the second loss leaves it `unfinished`, and its rows without a report
stay as they were. A red test run and an endpoint over 100 ms are results: they are never repeated.
"""

from __future__ import annotations

from collections.abc import Iterable

LISTING, MEASURING, ENTERING, PUBLISHING = "listing", "measuring", "entering", "publishing"
DONE, FAILED, STOPPED = "done", "failed", "stopped"
WAITING, PLACED, UNFINISHED = "waiting", "placed", "unfinished"
"""The states of a job, with `DONE`."""
TEST, TIME, ENTER = "test", "time", "enter"
MAX_ATTEMPTS = 2
NOTHING_MEASURED = "nothing_measured"
"""The reason of a run without a single result: it opens no pull request."""


def after_loss(attempts: int, *, complete: bool) -> str:
    """The state of a job whose VM the platform lost in its placement number `attempts`; `complete` when every row it
    renews has its report, so nothing is left to repeat."""
    if complete:
        return DONE
    return WAITING if attempts < MAX_ATTEMPTS else UNFINISHED


def following(state: str, jobs: Iterable[tuple[str, str]], *, measured: bool) -> tuple[str, str | None]:
    """The state of a run after its jobs `(kind, state)` changed, and the reason of a run that failed. `measured` says
    whether any of its rows has a report. A run whose results cannot be entered fails; one with unfinished rows goes
    on, because they are named in its pull request."""
    states = list(jobs)
    if any(job in (WAITING, PLACED) for _kind, job in states):
        return state, None
    if state == MEASURING:
        return (ENTERING, None) if measured else (FAILED, NOTHING_MEASURED)
    if state == ENTERING:
        return (PUBLISHING, None) if (ENTER, DONE) in states else (FAILED, "enter_unfinished")
    return state, None
