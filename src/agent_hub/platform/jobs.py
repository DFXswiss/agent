"""Background jobs of the platform area (ADR-027 section 4): the fold of the change count of the tables the fleet's
answer reads every 10 s (`agent_hub.platform.fleet.fold_changes`, migration `20261225091601_fleet_change`)."""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job
from agent_hub.platform.fleet import FOLD_CHANGES_SECONDS, fold_changes


def run_fleet_changes(context: Any) -> int:
    """One fold of the fleet's change rows into their total (`agent_hub.platform.fleet.fold_changes`)."""
    with context.pool.connection() as connection:
        return fold_changes(connection)


JOBS = (Job("platform.fleet_changes", FOLD_CHANGES_SECONDS, run_fleet_changes),)
