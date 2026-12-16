"""The job of auto-fix (ADR-1088 section 11): `autofix.sweep`, every `SWEEP_INTERVAL_SECONDS`, decides the consistent
conflicting pull requests and those with an order that is not ended (a lost signal, another hub process), wakes the
tasks whose newest main session ended while their order waits and reads the refusals of taken orders
(`detect.sweep_pass`). It never waits for a lock, and it runs one short transaction per pull request or order, so it
holds no lock a request needs longer than one decision (ADR-1191 section 3). Nothing runs while the feature
`auto_fix_conflicts` is off or no central pull request state is bound."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.jobs import Job

from . import detect, store

LOG = logging.getLogger("agent_hub.autofix")
SWEEP_INTERVAL_SECONDS = 60.0


def sweep(context: Any) -> int:
    """One pass; the number of events audited (logged when there were some), each counted after its commit."""
    switches = context.config.features
    if not store.enabled(switches):
        return 0
    events = detect.sweep_pass(
        context.pool, switches=switches, now=context.clock(), online_seconds=context.config.device_online_seconds
    )
    if events:
        LOG.info("autofix.sweep events=%d", len(events))
    return len(events)


JOBS = (Job("autofix.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
