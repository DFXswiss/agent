"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds, runs one pass of `executor.run_pass`. While the feature `merge_executor` is off - in every environment as it
ships - it does nothing; with it on, the fail-closed writer (`policy.Unconfigured`) still claims nothing until the
hub holds its own write credential (ADR-1316 D-1)."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MERGE_EXECUTOR
from agent_hub.jobs import Job
from agent_hub.merging import executor

LOG = logging.getLogger("agent_hub.merging")
INTERVAL_SECONDS = 10.0
DELAY_SECONDS = 30.0


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some). None while the feature is off."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


JOBS = (Job("merging.execute", INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS),)
