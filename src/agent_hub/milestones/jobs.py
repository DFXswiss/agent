"""The job of milestones (ADR-027 section 4; ADR-1049 section 4): `milestones.evaluate` every 60 seconds, first after
30 seconds, evaluates every milestone neither reached nor cancelled and records its transitions (cause `job`). It
catches what changes without a write of the area: the clock (at risk, overdue) and the state of a pull request (an
outcome or a watch report). While the feature `milestones` is off it does nothing."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import MILESTONES
from agent_hub.jobs import Job
from agent_hub.milestones import service

LOG = logging.getLogger("agent_hub.milestones")
INTERVAL_SECONDS = 60.0
DELAY_SECONDS = 30.0


def evaluate(context: Any) -> int:
    """One pass; the number of transitions recorded (logged when there were some). None while the feature is off."""
    if not context.config.features.enabled(MILESTONES):
        return 0
    recorded = service.evaluate_open(context.pool, context.clock)
    if recorded:
        LOG.info("milestones.evaluate transitions=%d", recorded)
    return recorded


JOBS = (Job("milestones.evaluate", INTERVAL_SECONDS, evaluate, initial_delay_seconds=DELAY_SECONDS),)
