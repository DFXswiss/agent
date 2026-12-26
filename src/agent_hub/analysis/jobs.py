"""Background job of the process analysis (ADR-027 section 4): the fold of the operations' counts every 10 s
(`agent_hub.analysis.counts.run_fold`, V54)."""

from __future__ import annotations

from typing import Any

from agent_hub.analysis.counts import FOLD_SECONDS, run_fold
from agent_hub.jobs import Job


def run_operation_counts(context: Any) -> int:
    """One pass of the fold of the operations' delta rows into their hours and days (`counts.run_fold`)."""
    with context.pool.connection() as connection:
        return run_fold(connection)


JOBS = [Job("analysis.operation_counts", FOLD_SECONDS, run_operation_counts)]
