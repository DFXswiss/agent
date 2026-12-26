"""Background job of the process analysis (ADR-027 section 4): the fold of the operations' counts every 10 s
(`agent_hub.analysis.counts.fold`, V54)."""

from __future__ import annotations

from typing import Any

from agent_hub.analysis.counts import FOLD_SECONDS, fold
from agent_hub.jobs import Job


def run_operation_counts(context: Any) -> int:
    """One fold of the operations' delta rows into their hours and days (`agent_hub.analysis.counts.fold`)."""
    with context.pool.connection() as connection:
        return fold(connection)


JOBS = [Job("analysis.operation_counts", FOLD_SECONDS, run_operation_counts)]
