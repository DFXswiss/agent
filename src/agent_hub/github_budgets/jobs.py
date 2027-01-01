"""Jobs of the GitHub budgets (ADR-1051, ADR-1914).

- `github_budgets.hub_meter` (every `hub_meter.FLUSH_SECONDS`): writes what the hub's own GitHub clients measured since
  the last pass (`hub_meter.METER.drain`) in one transaction (`store.record_hub`): their consumption into the capacity
  view and every hold of theirs as a defect (ADR-1914 section 2a). A failed write puts the figures back for the next
  pass (`Meter.restore`), so no hold is lost to a database that did not answer once. The meter belongs to its process,
  so the mirror process writes its own the same way (`agent_hub.mirror.server`, ADR-4716).
- `github_budgets.fold` (`FOLD_SECONDS` after its last pass): folds the executors' reports kept by
  `POST /v1/device/github-budgets` into the hours, the changes of the limit, the breakdown and the defect signal
  (`store.fold`, ADR-1914 section 2b), in steps of at most `store.FOLD_MAX_WEIGHT` of work and `store.FOLD_MAX_REPORTS`
  reports, one transaction each (`fold_reports`), so the request does only what ADR-1051 did and each step stays short
  (ADR-1191); a step deletes the reports it folded in that transaction (the owner's exception to E-66 of 2026-12-22,
  ADR-1914 gap G6). A pass repeats the steps until no report is left, at most for `FOLD_PASS_S` (`fold_due`, ADR-4716
  section 5), so a backlog is worked off as fast as the database takes it and not at one step a second. No step waits
  long for the global audit lock (`agent_hub.jobs.turns`). A refused or failed step folds and deletes nothing; the next
  one takes the same reports.
- `github_budgets.quota` (every `QUOTA_SECONDS`): keeps each identity's current share of the `core` quota with its name,
  the identity with the smallest one and the free share, the product of all shares, how long these are the current ones,
  and the order of the identities of each period as a new generation when it changed (`quota.keep_scarcest`), all in one
  transaction: figures and orders over all identities that no request of `GET /v1/platform/github-quota` and
  `GET /v1/platform/github-quota/identities` computes. It removes the generations no read may hold any more.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.github_budgets import hub_meter, quota, store
from agent_hub.jobs import Job, turns


def flush_hub_meter(context: Any, meter: hub_meter.Meter | None = None) -> int:
    """One pass of `github_budgets.hub_meter` (module docstring); the identities and resources it wrote."""
    found = hub_meter.METER if meter is None else meter
    taken = found.drain()
    if not taken:
        return 0
    try:
        with transaction(context.pool) as connection:
            store.record_hub(connection, taken, context.clock())
    except BaseException:
        found.restore(taken)
        raise
    return len(taken)


FOLD_JOB = "github_budgets.fold"
FOLD_SECONDS = 1.0
"""The pause between two passes of `github_budgets.fold`: an executor reports every 10 s, and a pass folds every report
there is, so the capacity view lags its reports by a second or two."""
FOLD_PASS_S = 5.0
"""How long a pass goes on beginning steps while reports are left (`fold_due`): the job runner sees the pass end, and a
stop of the process waits for no more than the step that runs then."""
FOLD: turns.Turns[str] = turns.Turns(FOLD_JOB)
"""How often the fold's step was refused a lock since no report was left: its next wait is longer
(`agent_hub.jobs.turns`)."""


def fold_reports(context: Any, wait_ms: int | None = None) -> int:
    """One step of `github_budgets.fold` (module docstring): one transaction, with `wait_ms` one that waits no longer
    for a lock (`turns.bound`); the reports it folded."""
    with transaction(context.pool) as connection:
        if wait_ms is not None:
            turns.bound(connection, wait_ms)
        return store.fold(connection)


def fold_due(context: Any, *, timer: Callable[[], float] = time.monotonic) -> int:
    """One pass of `github_budgets.fold` (module docstring): steps until no report is left, `FOLD_PASS_S` are over or
    its steps found a lock held too often or too long (`turns.Round.over`); the reports it folded."""
    total = 0
    until = timer() + FOLD_PASS_S
    with FOLD.round() as found:
        while not found.over:
            before = found.refusals
            folded = 0
            with found.step(FOLD_JOB, repeats=True) as wait_ms:
                folded = fold_reports(context, wait_ms)
            total += folded
            if found.refusals > before:
                continue
            if folded == 0:
                found.done(FOLD_JOB)
                break
            if timer() >= until:
                break
    return total


QUOTA_SECONDS = 10.0
"""The interval of `github_budgets.quota`: an executor reports every 10 s, so the current figures move no faster."""


def keep_quota(context: Any) -> str | None:
    """One pass of `github_budgets.quota` (module docstring); the identity it kept."""
    with transaction(context.pool) as connection:
        return quota.keep_scarcest(connection, context.clock())


JOBS = (
    Job("github_budgets.hub_meter", hub_meter.FLUSH_SECONDS, flush_hub_meter, initial_delay_seconds=10.0),
    Job(FOLD_JOB, FOLD_SECONDS, fold_due, initial_delay_seconds=5.0),
    Job("github_budgets.quota", QUOTA_SECONDS, keep_quota, initial_delay_seconds=6.0),
)
