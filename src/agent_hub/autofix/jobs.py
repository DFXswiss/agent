"""The job of auto-fix (ADR-1088 section 11): `autofix.sweep`, every `SWEEP_INTERVAL_SECONDS`, decides the consistent
conflicting pull requests and those with an order that is not ended (a lost signal, another hub process), wakes the
tasks whose newest main session ended while their order waits and reads the refusals of taken orders
(`detect.sweep_pass`). It never waits for a lock. Nothing runs while the
feature `auto_fix_conflicts` is off or no central pull request state is bound."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.sessions.effects import Effects

from . import detect, store

LOG = logging.getLogger("agent_hub.autofix")
SWEEP_INTERVAL_SECONDS = 60.0


def sweep(context: Any) -> int:
    """One pass; the number of events audited (logged when there were some), each counted after the commit."""
    switches = context.config.features
    if not store.enabled(switches):
        return 0
    effects = Effects()
    with transaction(context.pool) as connection:
        events = detect.sweep_pass(
            connection,
            switches=switches,
            now=context.clock(),
            online_seconds=context.config.device_online_seconds,
            effects=effects,
        )
    effects.flush()
    for event in events or []:
        store.count(event)
    if events:
        LOG.info("autofix.sweep events=%d", len(events))
    return len(events or [])


JOBS = (Job("autofix.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
