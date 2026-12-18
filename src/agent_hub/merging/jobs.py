"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds, runs one pass of `executor.run_pass`. While the feature `merge_executor` of `features.json` is off it does
nothing.

With it on, the first pass wires the executor once (`wire`): when the hub holds its merge App
(`HubConfig.merge_app`, `AGENT_HUB_MERGE_APP_*`) the writer is `github_writer.AppWriter` and the assessor
`assessor.PolicyAssessor` over the decision engine of ADR-1658, reading the trusted configuration through the same
App; without it both stay fail-closed (`policy.Unconfigured`, `policy.Unassessed`) and the executor claims nothing.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR
from agent_hub.jobs import Job
from agent_hub.merging import executor, policy
from agent_hub.merging.assessor import PolicyAssessor
from agent_hub.merging.github_writer import AppWriter

LOG = logging.getLogger("agent_hub.merging")
INTERVAL_SECONDS = 10.0
DELAY_SECONDS = 30.0


class _Wired:
    """Whether this process wired the executor already (one wiring per process)."""

    done = False


def wire(context: Any) -> bool:
    """Configure the writer and the assessor from the hub's merge App (module docstring); whether the hub has one."""
    app = getattr(context.config, "merge_app", None)
    if app is None:
        return False
    writer = AppWriter(app)
    criteria = context.config.features.enabled(MERGE_CRITERIA_HUB)
    assessor = PolicyAssessor(context.pool, context.clock, writer, criteria_on_hub=criteria)
    policy.configure(assessor=assessor, writer_=writer)
    LOG.info("merging.execute wired app_id=%d", app.app_id)
    return True


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some), 0 while the feature is off."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    if not _Wired.done:
        wire(context)
        _Wired.done = True
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


JOBS = (Job("merging.execute", INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS),)
