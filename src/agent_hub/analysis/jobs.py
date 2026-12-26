"""Background jobs of the process analysis (ADR-027 section 4), both every 10 s: the fold of the sessions' figures
(`agent_hub.analysis.figures.run_fold`, V54) and of the operations' counts (`agent_hub.analysis.counts.run_fold`, V54).
"""

from __future__ import annotations

from typing import Any

from agent_hub.analysis import counts, figures
from agent_hub.jobs import Job


def run_operation_counts(context: Any) -> int:
    """One pass of the fold of the operations' delta rows into their hours and days (`counts.run_fold`)."""
    with context.pool.connection() as connection:
        return counts.run_fold(connection)


JOBS = [
    Job("analysis.session_figures", figures.FOLD_SECONDS, figures.run_fold),
    Job("analysis.operation_counts", counts.FOLD_SECONDS, run_operation_counts),
]
