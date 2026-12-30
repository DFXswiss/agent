"""Jobs of the GitHub budgets (ADR-1051, ADR-1914).

- `github_budgets.hub_meter` (every `hub_meter.FLUSH_SECONDS`): writes what the hub's own GitHub clients measured since
  the last pass (`hub_meter.METER.drain`) in one transaction (`store.record_hub`): their consumption into the capacity
  view and every hold of theirs as a defect (ADR-1914 section 2a). A failed write puts the figures back for the next
  pass (`Meter.restore`), so no hold is lost to a database that did not answer once.
- `github_budgets.fold` (every `FOLD_SECONDS`): folds the executors' reports kept by `POST /v1/device/github-budgets`
  into the hours, the changes of the limit, the breakdown and the defect signal (`store.fold`, ADR-1914 section 2b),
  at most `store.FOLD_MAX_WEIGHT` of work and `store.FOLD_MAX_REPORTS` reports per pass in one transaction, so the
  request does only what ADR-1051 did and each pass stays within its maximum (ADR-1191), and deletes the reports it
  folded in that transaction (the owner's exception to E-66 of 2026-12-22, ADR-1914 gap G6). A failed pass folds and
  deletes nothing; the next one takes the same reports.
- `github_budgets.quota` (every `QUOTA_SECONDS`): keeps each identity's current share of the `core` quota with its name,
  the identity with the smallest one and the free share of all of them together, how long these are the current ones,
  and the order of the identities of each period as a new generation when it changed (`quota.keep_scarcest`), all in one
  transaction: figures and orders over all identities that no request of `GET /v1/platform/github-quota` and
  `GET /v1/platform/github-quota/identities` computes. It removes the generations no read may hold any more.
"""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.github_budgets import hub_meter, quota, store
from agent_hub.jobs import Job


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


FOLD_SECONDS = 1.0
"""The interval of `github_budgets.fold`: an executor reports every 10 s, and a pass folds one report at the contract's
maximum or several small ones, so the capacity view lags its reports by a few seconds."""


def fold_reports(context: Any) -> int:
    """One pass of `github_budgets.fold` (module docstring); the reports it folded."""
    with transaction(context.pool) as connection:
        return store.fold(connection)


QUOTA_SECONDS = 10.0
"""The interval of `github_budgets.quota`: an executor reports every 10 s, so the current figures move no faster."""


def keep_quota(context: Any) -> str | None:
    """One pass of `github_budgets.quota` (module docstring); the identity it kept."""
    with transaction(context.pool) as connection:
        return quota.keep_scarcest(connection, context.clock())


JOBS = (
    Job("github_budgets.hub_meter", hub_meter.FLUSH_SECONDS, flush_hub_meter, initial_delay_seconds=10.0),
    Job("github_budgets.fold", FOLD_SECONDS, fold_reports, initial_delay_seconds=5.0),
    Job("github_budgets.quota", QUOTA_SECONDS, keep_quota, initial_delay_seconds=6.0),
)
